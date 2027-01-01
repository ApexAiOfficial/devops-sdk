"""The examples stay correct: their contract checks pass and their settings parse."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from apexai_devops_sdk.config import SettingError

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
sys.path.insert(0, str(EXAMPLES))
sys.path.insert(0, str(EXAMPLES / "compose_monitor"))

from compose_monitor import wiring  # noqa: E402
from compose_monitor.wiring import services  # noqa: E402
from custom_adapter import (  # noqa: E402, F401
    test_a_beat_that_cannot_be_right_is_unobservable,
    test_a_recent_beat_is_healthy,
    test_the_heartbeat_adapter_meets_the_contract,
)


def test_the_compose_monitor_parses_its_services() -> None:
    parsed = services({"MONITOR_SERVICES": "web=shop/app, jobs=shop/worker"})
    assert {target: where.container for target, where in parsed.items()} == {
        "web": "shop-app-1",
        "jobs": "shop-worker-1",
    }
    for bad in ("", "web=shop", "web=shop/app,web=shop/app", "=shop/app"):
        with pytest.raises(SettingError):
            services({"MONITOR_SERVICES": bad})


def test_the_compose_monitor_watches_everything_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: dict[str, Any] = {}
    monkeypatch.setattr(wiring, "read_only_host_wiring", lambda _adapter, **kw: given.update(kw))
    wiring.runtime(
        {
            "MONITOR_SERVICES": "web=shop/app, jobs=shop/worker",
            "MONITOR_CONTROLLER_ID": "ctl_" + "0" * 32,
        }
    )
    assert {(w.target_id, w.predicate_id, w.interval_seconds) for w in given["watches"]} == {
        (target, predicate, 60.0)
        for target in ("web", "jobs")
        for predicate in ("service_running", "service_healthy")
    }
    assert given["max_unconfirmed_retirements"] == 2
