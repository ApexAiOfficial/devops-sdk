"""The Telegram attention sink, against a fake Bot API process (offline)."""

from __future__ import annotations

import http.client
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from apexai_devops_sdk import AttentionNotice, ContractError
from apexai_devops_sdk.telegram import TelegramAttentionSink, render
from apexai_devops_sdk.testing import TELEGRAM_OK, FakeTelegramApi

TOKEN = "123456789:" + "A" * 35  # a synthetic token in the Bot API's shape
KEY = "EXAMPLE_BOT_TOKEN"
FIRST, SECOND = 100000001, 100000002  # synthetic chat ids


@pytest.fixture
def api(tmp_path: Path) -> Iterator[FakeTelegramApi]:
    with FakeTelegramApi(tmp_path) as served:
        yield served


def _token_file(tmp: Path, *, mode: int = 0o600, text: str | None = None) -> Path:
    path = tmp / "bot.env"
    path.write_text(text if text is not None else f"# a comment\n{KEY}={TOKEN}\n", encoding="utf-8")
    path.chmod(mode)
    return path


def _sink(tmp: Path, api: FakeTelegramApi, *chats: int, **kwargs: Any) -> TelegramAttentionSink:
    state = tmp / "delivered"
    state.mkdir(mode=0o700, exist_ok=True)
    options: dict[str, Any] = {
        "token_key": KEY,
        "chat_ids": chats or (FIRST,),
        "state_dir": state,
        "api_base": api.base_url,
    }
    options.update(kwargs)
    if "token_file" not in options:  # a test's own token file is never overwritten
        options["token_file"] = _token_file(tmp)
    return TelegramAttentionSink(**options)


def _notice(work: str = "1", attempt: int = 1) -> dict[str, Any]:
    return {
        "notification_id": "ntf_" + work * 32,
        "work_id": "wrk_" + work * 32,
        "attention_kind": "rearmable_blocker",
        "incident_id": "inc_" + "2" * 32,
        "desired_revision": 3,
        "target_id": "example-target",
        "decision_state": "blocked",
        "reason_code": "remedy_unresolvable",
        "recovery_kind": None,
        "attempt": attempt,
        "settled_at": "2026-10-29T07:00:00Z",
    }


def test_an_offer_is_delivered_once_and_then_de_duplicated(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    sink = _sink(tmp_path, api)
    assert sink.offer(_notice()) == "accepted"
    [request] = api.requests()
    assert request["path"] == f"/bot{TOKEN}/sendMessage"
    assert request["body"]["chat_id"] == FIRST
    assert request["body"]["text"] == render(AttentionNotice.from_payload(_notice()))
    assert "parse_mode" not in request["body"], "plain text: nothing is read as markup"
    assert sink.offer(_notice(attempt=2)) == "accepted"
    assert len(api.requests()) == 1, "a notice already delivered is never sent again"


def test_a_refusing_chat_is_refused_and_never_retried(tmp_path: Path, api: FakeTelegramApi) -> None:
    api.answer(TELEGRAM_OK, **{str(SECOND): [403, {"ok": False}]})
    sink = _sink(tmp_path, api, FIRST, SECOND)
    assert sink.offer(_notice()) == "accepted"
    assert sink.offer(_notice()) == "accepted"
    assert sorted(r["body"]["chat_id"] for r in api.requests()) == [FIRST, SECOND]
    api.answer([400, {"ok": False}])
    other = tmp_path / "other"
    other.mkdir()
    lonely = _sink(other, api, SECOND)
    assert lonely.offer(_notice("3")) == "refused"


def test_a_transient_failure_is_retried_without_starving_other_chats(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    api.answer(TELEGRAM_OK, **{str(FIRST): [502, "bad gateway"]})
    sink = _sink(tmp_path, api, FIRST, SECOND)
    assert sink.offer(_notice()) == "failed"
    assert {r["body"]["chat_id"] for r in api.requests()} == {FIRST, SECOND}
    api.answer(TELEGRAM_OK)
    assert sink.offer(_notice()) == "accepted"
    sent = [r["body"]["chat_id"] for r in api.requests()]
    assert sent.count(SECOND) == 1 and sent.count(FIRST) == 2


def test_a_stalled_api_fails_within_the_deadline(tmp_path: Path, api: FakeTelegramApi) -> None:
    api.answer(["stall", None])
    began = time.monotonic()
    assert _sink(tmp_path, api, deadline_seconds=0.5).offer(_notice()) == "failed"
    assert time.monotonic() - began < 2.0


@pytest.mark.parametrize(
    ("mode", "text"),
    [
        (0o640, None),
        (0o600, "EXAMPLE_BOT_TOKEN=not-a-token\n"),
        (0o600, "OTHER_KEY=123456789:" + "A" * 35 + "\n"),
        (0o600, "# EXAMPLE_BOT_TOKEN=123456789:" + "A" * 35 + "\n"),
    ],
    ids=["group-readable", "malformed", "other-key", "commented"],
)
def test_an_unusable_token_file_sends_nothing(
    tmp_path: Path, api: FakeTelegramApi, mode: int, text: str | None
) -> None:
    sink = _sink(tmp_path, api, token_file=_token_file(tmp_path, mode=mode, text=text))
    assert not sink.check()
    assert sink.offer(_notice()) == "failed" and api.requests() == []


def test_an_unsafe_state_directory_sends_nothing(tmp_path: Path, api: FakeTelegramApi) -> None:
    sink = _sink(tmp_path, api)
    os.chmod(tmp_path / "delivered", 0o777)
    assert not sink.check()
    assert sink.offer(_notice()) == "failed" and api.requests() == []


def test_a_foreign_object_at_a_marker_s_name_is_never_taken_as_proof(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    sink = _sink(tmp_path, api)
    (tmp_path / "delivered" / f"ntf_{'1' * 32}.{FIRST}").mkdir()
    assert sink.offer(_notice()) == "failed" and api.requests() == []


def test_a_payload_outside_the_contract_sends_nothing_and_is_retried(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    assert _sink(tmp_path, api).offer({"notification_id": "nope"}) == "failed"
    assert api.requests() == []


@pytest.mark.parametrize(
    "kwargs",
    [
        {"chat_ids": ()},
        {"chat_ids": (FIRST, FIRST)},
        {"chat_ids": (0,)},
        {"chat_ids": (2**63,)},
        {"token_key": "lower"},
        {"api_base": "http://example.com"},
        {"api_base": "https://user@api.example.com"},
        {"api_base": "https://api.example.com/path"},
        {"deadline_seconds": 2.5},
        {"deadline_seconds": float("nan")},
        {"token_file": "relative.env"},
    ],
    ids=["no-chats", "repeated-chat", "zero-chat", "huge-chat", "bad-key", "plain-http",
         "userinfo", "a-path", "long-deadline", "nan-deadline", "relative-token"],
)  # fmt: skip
def test_a_bad_configuration_is_refused(
    tmp_path: Path, api: FakeTelegramApi, kwargs: dict[str, Any]
) -> None:
    with pytest.raises(ContractError):
        _sink(tmp_path, api, **kwargs)


def test_the_token_never_appears_in_the_sink_s_repr(tmp_path: Path, api: FakeTelegramApi) -> None:
    sink = _sink(tmp_path, api)
    assert TOKEN not in repr(sink) and str(tmp_path) not in repr(sink)


def test_a_stalling_chat_cannot_starve_the_one_after_it(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    """Each retry starts at a different chat, so the second chat is told on a retry."""

    api.answer(TELEGRAM_OK, **{str(FIRST): ["stall", None]})
    sink = _sink(tmp_path, api, FIRST, SECOND, deadline_seconds=0.5)
    assert sink.offer(_notice(attempt=0)) == "failed"  # FIRST stalls and spends the deadline
    assert sink.offer(_notice(attempt=1)) == "failed"  # SECOND first now: told, FIRST still owed
    assert any(r["body"]["chat_id"] == SECOND for r in api.requests()), api.requests()
    assert (tmp_path / "delivered" / f"ntf_{'1' * 32}.{SECOND}").is_file()


def test_a_payload_the_sdk_cannot_read_is_retried_never_dropped(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    assert _sink(tmp_path, api).offer({**_notice(), "attempt": "two"}) == "failed"


def test_markers_prove_nothing_in_a_directory_others_can_write(
    tmp_path: Path, api: FakeTelegramApi
) -> None:
    sink = _sink(tmp_path, api)
    assert sink.offer(_notice()) == "accepted"
    os.chmod(tmp_path / "delivered", 0o777)
    assert sink.offer(_notice()) == "failed", "a forged marker could suppress an alert"


def test_a_malformed_api_base_is_a_contract_error(tmp_path: Path, api: FakeTelegramApi) -> None:
    for base in ("https://api.example.com:99999", "https://[::1"):
        with pytest.raises(ContractError):
            _sink(tmp_path, api, api_base=base)


def test_a_live_kind_is_never_rendered_as_settled() -> None:
    """``repeated_failure`` is about a decision that has not settled: it is still failing."""

    live = dict(_notice(), attention_kind="repeated_failure", decision_state="detected")
    text = render(AttentionNotice.from_payload(live))
    assert "settled" not in text, text
    assert "repeated_failure: decision wrk_" in text and "is still detected" in text, text
    assert "reason: remedy_unresolvable" in text, text
    settled = render(AttentionNotice.from_payload(_notice()))
    assert "settled blocked" in settled, settled


def test_a_notice_without_settled_at_is_never_rendered_as_settled() -> None:
    """The notice's own ``settled_at`` decides, for any kind: absent, nothing has settled."""

    open_notice = dict(_notice(), settled_at=None)
    text = render(AttentionNotice.from_payload(open_notice))
    assert "settled blocked" not in text and "is blocked, not settled" in text, text


@pytest.mark.parametrize("mode", ["drip", "drip-body"], ids=["headers", "body"])
def test_an_answer_that_drips_is_cut_off_at_the_deadline(
    tmp_path: Path, api: FakeTelegramApi, mode: str
) -> None:
    """One deadline for the whole answer, not a new one for every byte; one request."""

    api.answer([mode, TELEGRAM_OK[1]])
    began = time.monotonic()
    assert _sink(tmp_path, api, deadline_seconds=0.5).offer(_notice()) == "failed"
    assert time.monotonic() - began < 1.5
    assert len(api.requests()) == 1


def test_a_delivery_answered_as_the_deadline_passes_is_not_sent_again(
    tmp_path: Path, api: FakeTelegramApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole answer arrived, so the message is known to be delivered: it is marked told."""

    read = http.client.HTTPResponse.read

    def slowly(self: http.client.HTTPResponse, *args: Any) -> bytes:
        raw = read(self, *args)
        time.sleep(0.6)
        return raw

    monkeypatch.setattr(http.client.HTTPResponse, "read", slowly)
    sink = _sink(tmp_path, api, deadline_seconds=0.5)
    assert sink.offer(_notice(attempt=1)) == "accepted"
    assert sink.offer(_notice(attempt=2)) == "accepted"
    assert len(api.requests()) == 1


def _resolves_to(monkeypatch: pytest.MonkeyPatch, *ports: int, after: float = 0.0) -> None:
    def lookup(*_args: Any, **_kwargs: Any) -> list[Any]:
        time.sleep(after)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)) for p in ports]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)


def test_every_address_of_the_host_shares_the_deadline(
    tmp_path: Path, api: FakeTelegramApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as full:
        full.bind(("127.0.0.1", 0))
        full.listen(0)
        port = full.getsockname()[1]
        waiting = [socket.socket() for _ in range(4)]  # fills the queue: the next one hangs
        try:
            for client in waiting:
                client.setblocking(False)
                client.connect_ex(("127.0.0.1", port))
            _resolves_to(monkeypatch, port, port, port, port)
            began = time.monotonic()
            assert _sink(tmp_path, api, deadline_seconds=0.5).offer(_notice()) == "failed"
            assert time.monotonic() - began < 1.5
        finally:
            for client in waiting:
                client.close()


def test_a_refusing_address_gives_way_to_the_next(
    tmp_path: Path, api: FakeTelegramApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))  # bound and not listening: a connection is refused
        _resolves_to(monkeypatch, closed.getsockname()[1], int(api.base_url.rpartition(":")[2]))
        assert _sink(tmp_path, api).offer(_notice()) == "accepted"
    assert len(api.requests()) == 1


def test_nothing_is_sent_after_a_name_lookup_that_outlasts_the_deadline(
    tmp_path: Path, api: FakeTelegramApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    _resolves_to(monkeypatch, int(api.base_url.rpartition(":")[2]), after=0.3)
    assert _sink(tmp_path, api, deadline_seconds=0.2).offer(_notice()) == "failed"
    assert api.requests() == []


_TLS_API = r"""
import socket, ssl, sys, time
certificate, key, mode = sys.argv[1:]
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain(certificate, key)
server = socket.create_server(("127.0.0.1", 0))
print(server.getsockname()[1], flush=True)
while True:
    peer, _ = server.accept()
    if mode == "silent":  # never answers the handshake
        time.sleep(30)
    try:
        with context.wrap_socket(peer, server_side=True) as stream:
            request = b""
            while not request.endswith(b"}"):
                request += stream.recv(65536)
            answer = b'HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\n{"ok": true}'
            for start in range(0, len(answer), 1 if mode == "drip" else len(answer)):
                stream.sendall(answer[start:] if mode != "drip" else answer[start:start + 1])
                time.sleep(0.1 if mode == "drip" else 0)
    except OSError:
        pass
"""


def test_no_work_is_begun_for_a_chat_once_the_deadline_has_passed(
    tmp_path: Path, api: FakeTelegramApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preparing a request takes time too: with many chats it would add up after the deadline."""
    begun: list[int] = []

    def slow(_token: str, chat: int, _text: str, deadline: float) -> str:
        begun.append(chat)
        time.sleep(max(deadline - time.monotonic(), 0) + 0.01)
        return "failed"

    sink = _sink(tmp_path, api, FIRST, SECOND, deadline_seconds=0.2)
    monkeypatch.setattr(sink, "_send", slow)
    assert sink.offer(_notice(attempt=0)) == "failed"
    assert begun == [FIRST]


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl makes the certificate")
@pytest.mark.parametrize(
    ("mode", "trusted", "outcome"),
    [("answer", True, "accepted"), ("answer", False, "failed"),
     ("drip", True, "failed"), ("silent", True, "failed")],
    ids=["delivered", "untrusted-certificate", "dripping", "silent-handshake"],
)  # fmt: skip
def test_over_tls_the_certificate_is_checked_and_the_deadline_holds(
    tmp_path: Path,
    api: FakeTelegramApi,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    trusted: bool,
    outcome: str,
) -> None:
    certificate, key = tmp_path / "certificate.pem", tmp_path / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
         "-nodes", "-days", "2", "-subj", "/CN=localhost", "-addext",
         "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(certificate)],
        check=True, capture_output=True,
    )  # fmt: skip
    if trusted:
        monkeypatch.setenv("SSL_CERT_FILE", str(certificate))
    command = [sys.executable, "-I", "-c", _TLS_API, str(certificate), str(key), mode]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as server:
        try:
            assert server.stdout is not None
            base = f"https://localhost:{int(server.stdout.readline())}"
            sink = _sink(tmp_path, api, api_base=base, deadline_seconds=1.0)
            began = time.monotonic()
            assert sink.offer(_notice()) == outcome
            assert time.monotonic() - began < 1.9
        finally:
            server.kill()
