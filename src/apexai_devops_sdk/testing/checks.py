"""Contract checks a host runs against its own adapter, in its own test suite.

:func:`check_target_adapter` exercises a :class:`~apexai_devops_sdk.contract.TargetAdapter`
over the targets and predicates the host declares and returns every
violation it finds (an empty list passes); :func:`assert_target_adapter`
raises one ``AssertionError`` naming them all. They judge the contract only,
never the host's semantics: whether a given state *should* be broken is the
host's own test to write.

For every pair of a declared target and a declared predicate:

- ``observe`` answers twice in a row (an adapter that keeps a connection or
  a handle open between calls fails the second), each time with an
  :class:`~apexai_devops_sdk.contract.Observation` naming that target and
  predicate, within ``observation_timeout_seconds``;
- ``observe`` answers once more in a forked child, as the engine calls it, and
  that answer is held to the same rules (``forked=False`` skips this, for
  example where forking is unsupported);
- ``condition_class`` names a broken observation, and ``select_remedy``
  offers nothing or a remedy for that same condition, for a synthetic broken
  observation as well as for any the adapter produced itself.

For every declared target, ``target_fingerprint`` answers the same identifier
twice and ``desired_revision`` a whole number.

An unknown target, asked about each declared predicate, and an unknown
predicate, asked about each declared target, are never observed conclusively.
Their names are new at every run, so an adapter cannot pass by knowing them.

The looks in this process cannot be interrupted: one that never returns hangs
the check, so run it under your test runner's own timeout. Only the look in
the forked child is stopped when its time is up.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import secrets
import select
import signal
import time
from collections.abc import Iterable
from typing import Any, Final, cast

from apexai_devops_sdk._bounded import bounded_seconds
from apexai_devops_sdk.contract import (
    Observation,
    Outcome,
    Remedy,
    TargetAdapter,
    is_closed_word,
    is_identifier,
    is_whole_number,
    utc_timestamp,
)

# What the unknown names start with; each run adds a random ending.
UNKNOWN_TARGET = "contract-check-unknown-target"
UNKNOWN_PREDICATE = "contract-check-unknown-predicate"
_FORK_GRACE_SECONDS: Final = 1.0
_END: Final = b"\0"  # never inside JSON


def check_target_adapter(
    adapter: object,
    *,
    targets: Iterable[str],
    predicates: Iterable[str],
    forked: bool = True,
) -> list[str]:
    """Every contract violation of ``adapter`` over every pair of ``targets`` and ``predicates``."""

    # The property is read before the protocol check: on Python 3.11, isinstance against a
    # runtime-checkable protocol evaluates properties, so a raising one would escape it.
    try:
        timeout = getattr(adapter, "observation_timeout_seconds")  # noqa: B009
    except AttributeError:
        return ["the adapter does not implement TargetAdapter"]
    except Exception as failed:  # noqa: BLE001 - a raise is itself the violation
        return [f"observation_timeout_seconds raised {type(failed).__name__}"]
    try:
        implements = isinstance(adapter, TargetAdapter)
    except Exception as failed:  # noqa: BLE001 - 3.11 evaluates the property again
        return [f"observation_timeout_seconds raised {type(failed).__name__}"]
    if not implements:
        return ["the adapter does not implement TargetAdapter"]
    return _check(cast(TargetAdapter, adapter), timeout, targets, predicates, forked=forked)


def _check(
    adapter: TargetAdapter,
    timeout: Any,
    targets: Iterable[str],
    predicates: Iterable[str],
    *,
    forked: bool,
) -> list[str]:
    problems: list[str] = []
    bound = bounded_seconds(timeout)
    if bound is None:
        problems.append("observation_timeout_seconds is not above zero and at most one day")
        bound = math.inf
    listed_targets, listed_predicates = tuple(targets), tuple(predicates)
    if not listed_targets or not listed_predicates:
        return [*problems, "anti-vacuity: no targets or no predicates to check"]
    for target in listed_targets:
        problems += _target(adapter, target)
        for predicate in listed_predicates:
            for _call in range(2):  # a single-use adapter fails the second call
                problems += _look(adapter, target, predicate, timeout=bound)
            problems += _synthetic_broken(adapter, target, predicate)
            if forked and hasattr(os, "fork"):
                problems += _forked_look(adapter, target, predicate, timeout=bound)
    ending = secrets.token_hex(8)
    for predicate in listed_predicates:
        problems += _look(
            adapter, f"{UNKNOWN_TARGET}-{ending}", predicate, known=False, timeout=bound
        )
    for target in listed_targets:
        problems += _look(
            adapter, target, f"{UNKNOWN_PREDICATE}-{ending}", known=False, timeout=bound
        )
    return sorted(set(problems), key=problems.index)


def assert_target_adapter(
    adapter: object,
    *,
    targets: Iterable[str],
    predicates: Iterable[str],
    forked: bool = True,
) -> None:
    """Raise ``AssertionError`` listing every violation, or return."""

    problems = check_target_adapter(adapter, targets=targets, predicates=predicates, forked=forked)
    if problems:
        raise AssertionError("target adapter contract: " + "; ".join(problems))


def _target(adapter: TargetAdapter, target: str) -> list[str]:
    problems: list[str] = []
    try:
        first, second = adapter.target_fingerprint(target), adapter.target_fingerprint(target)
    except Exception as failed:  # noqa: BLE001
        return [f"{target}: target_fingerprint raised {type(failed).__name__}"]
    if not is_identifier(first):
        problems.append(f"{target}: target_fingerprint is not an identifier")
    elif first != second:
        problems.append(f"{target}: target_fingerprint is not stable across two calls")
    try:
        revision = adapter.desired_revision(target)
    except Exception as failed:  # noqa: BLE001
        return [*problems, f"{target}: desired_revision raised {type(failed).__name__}"]
    if not is_whole_number(revision):
        problems.append(f"{target}: desired_revision is not a whole number in range")
    return problems


def _look(
    adapter: TargetAdapter,
    target: str,
    predicate: str,
    *,
    timeout: float,
    known: bool = True,
    where: str = "",
) -> list[str]:
    where = where or f"{target}/{predicate}"
    began = time.monotonic()
    try:
        observation = adapter.observe(target, predicate)
    except Exception as failed:  # noqa: BLE001
        return [f"{where}: observe raised {type(failed).__name__} (answer unobservable instead)"]
    spent = time.monotonic() - began
    if not isinstance(observation, Observation):
        return [f"{where}: observe did not return an Observation"]
    problems: list[str] = []
    if spent > timeout:
        problems.append(f"{where}: observe took longer than observation_timeout_seconds")
    if (observation.target_id, observation.predicate_id) != (target, predicate):
        problems.append(f"{where}: the observation names another target or predicate")
    if not known and observation.conclusive:
        problems.append(f"{where}: an unknown target or predicate was observed conclusively")
    if observation.reason_code and not is_closed_word(observation.reason_code):
        problems.append(f"{where}: reason_code is not a closed word")
    if observation.outcome is Outcome.OBSERVED_BROKEN:
        problems += _classify(adapter, target, observation, where)
    return problems


def _synthetic_broken(adapter: TargetAdapter, target: str, predicate: str) -> list[str]:
    """``condition_class`` and ``select_remedy`` on a broken look the adapter did not make."""

    broken = Observation(
        target_id=target,
        predicate_id=predicate,
        outcome=Outcome.OBSERVED_BROKEN,
        observed_at=utc_timestamp(),
        source_id="contract-check",
    )
    return _classify(adapter, target, broken, f"{target}/{predicate} (a synthetic broken look)")


def _classify(
    adapter: TargetAdapter, target: str, observation: Observation, where: str
) -> list[str]:
    try:
        condition = adapter.condition_class(observation)
    except Exception as failed:  # noqa: BLE001
        return [f"{where}: condition_class raised {type(failed).__name__}"]
    if not is_identifier(condition):
        return [f"{where}: condition_class is not an identifier"]
    try:
        remedy = adapter.select_remedy(target, condition)
    except Exception as failed:  # noqa: BLE001
        return [f"{where}: select_remedy raised {type(failed).__name__}"]
    if remedy is not None and (
        not isinstance(remedy, Remedy) or remedy.condition_class != condition
    ):
        return [f"{where}: select_remedy returned a remedy for another condition"]
    return []


def _forked_look(
    adapter: TargetAdapter, target: str, predicate: str, *, timeout: float
) -> list[str]:
    """The same judgement of one look, made in a forked child, as the engine runs it."""

    where = f"{target}/{predicate} (in a forked child)"
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:  # the child: never returns into the test runner
        try:
            os.close(reader)
            try:
                found = _look(adapter, target, predicate, timeout=timeout, where=where)
            except BaseException as ended:  # noqa: BLE001 - even an exit is reported as a raise
                found = [f"{where}: observe raised {type(ended).__name__}"]
            _write_all(writer, json.dumps(found).encode() + _END)
        finally:
            os._exit(0)
    os.close(writer)
    wait = (timeout if math.isfinite(timeout) else 10.0) + _FORK_GRACE_SECONDS
    try:
        answer = _read_answer(reader, time.monotonic() + wait)
    finally:
        os.close(reader)
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)  # it has answered, or it never will
        os.waitpid(pid, 0)
    if answer is None:
        return [f"{where}: observe did not answer within its timeout"]
    return [str(problem) for problem in json.loads(answer)]


def _write_all(descriptor: int, data: bytes) -> None:
    while data:
        data = data[os.write(descriptor, data) :]


def _read_answer(descriptor: int, deadline: float) -> bytes | None:
    """The child's answer up to its end mark, or ``None`` if it ends or runs late without one."""

    answer = bytearray()
    while not answer.endswith(_END):
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([descriptor], [], [], left)[0]:
            return None
        chunk = os.read(descriptor, 65536)
        if not chunk:
            return None
        answer += chunk
    return bytes(answer[: -len(_END)])
