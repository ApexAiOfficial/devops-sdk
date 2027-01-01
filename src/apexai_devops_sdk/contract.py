"""The host contract: what a host gives the DevOps engine, and what it is offered back.

This module is engine-neutral: it imports nothing from the engine, so a host
can build and test its adapters with this SDK alone. :mod:`apexai_devops_sdk.engine`
converts these values into the engine's own types at run time.

The contract has two directions:

- **Observation** (host to engine). A :class:`TargetAdapter` answers one
  question at a time: "is predicate P true of target T right now?" with an
  :class:`Observation`. Only ``OBSERVED_BROKEN`` can ever lead to a decision;
  ``UNOBSERVABLE`` and ``ERROR`` are never acted on. When an adapter cannot
  tell, it must say so rather than guess.
- **Attention** (engine to host). When a decision needs a person, the engine
  offers an :class:`AttentionNotice` to the host's :class:`AttentionSink`,
  which answers with a :class:`SinkOutcome`. Offers are at least once; every
  notice carries a ``notification_id`` so a sink can de-duplicate.

Every value here is closed words, identifiers and primitives. Nothing an
adapter returns should carry free text from the system it observes (logs,
error output, environment): such text can hold secrets, and observations may
be published to operators.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable

CONTRACT_VERSION: Final = "1"
"""The host contract this SDK implements. A breaking change raises it."""

MAX_DETAIL_BYTES: Final = 4096
"""An observation's ``detail``, as compact JSON, is at most this many bytes."""

MAX_INTEGER: Final = 2**63 - 1
"""The largest integer a contract field holds (a signed 64-bit integer)."""

IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
"""Target, predicate, source, action and condition identifiers."""

CLOSED_WORD: Final = re.compile(r"[a-z0-9][a-z0-9_.:-]{0,63}")
"""Reason codes and other closed vocabulary: lower case, no spaces, no free text."""

NOTIFICATION_ID: Final = re.compile(r"ntf_[0-9a-f]{8,64}")
"""The shape of an attention notification's identifier."""

_TIMESTAMP = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]{1,6})?Z"
)


class ContractError(ValueError):
    """A value outside the host contract. The message names the field, never its content."""


def is_identifier(value: object) -> bool:
    """Whether ``value`` is a contract identifier."""

    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def is_closed_word(value: object) -> bool:
    """Whether ``value`` is a closed vocabulary word (a reason code, a state word)."""

    return isinstance(value, str) and CLOSED_WORD.fullmatch(value) is not None


def is_whole_number(value: object) -> bool:
    """Whether ``value`` is an integer from 0 to :data:`MAX_INTEGER` (and not a ``bool``)."""

    return type(value) is int and 0 <= value <= MAX_INTEGER


def _is_timestamp(value: object) -> bool:
    """Whether ``value`` is a contract timestamp that names a real date and time."""

    shape = _TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if shape is None:
        return False
    year, month, day, hour, minute, second = (int(part) for part in shape.groups())
    try:
        datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    except ValueError:
        return False
    return True


def utc_timestamp(moment: datetime | None = None) -> str:
    """``moment`` (default: now) as the contract's timestamp, ISO 8601 in UTC with ``Z``."""

    when = datetime.now(UTC) if moment is None else moment
    if when.tzinfo is None:
        raise ContractError("timestamp: a naive datetime has no time zone")
    return when.astimezone(UTC).isoformat().replace("+00:00", "Z")


class Outcome(StrEnum):
    """The four results of one observation. Only ``OBSERVED_BROKEN`` can lead to action."""

    OBSERVED_HEALTHY = "observed_healthy"
    OBSERVED_BROKEN = "observed_broken"
    UNOBSERVABLE = "unobservable"
    ERROR = "error"


def _primitive(value: object) -> bool:
    """A detail value: a number, a bool, ``None``, or a string that is an identifier.

    Strings are held to the identifier shape (no spaces, no slashes, at most
    128 characters), so free text such as a log line, an error message or a
    path cannot ride in a detail.
    """

    if value is None or isinstance(value, (bool, int)):
        return True
    if isinstance(value, str):
        return IDENTIFIER.fullmatch(value) is not None
    return isinstance(value, float) and math.isfinite(value)


@dataclass(frozen=True, slots=True)
class Observation:
    """One fresh, bounded observation of a named predicate on a target.

    ``detail`` holds small primitives only: numbers, bools, ``None`` and
    identifier-shaped strings (no nested values, no free text), at most
    :data:`MAX_DETAIL_BYTES` as JSON. It is copied when the observation is
    made, so a caller that reuses its own mapping cannot change it later.
    ``target_fingerprint`` identifies what the target currently *is* (for
    example a store and the bot it serves): when it changes, the engine
    treats the target as a different one.
    """

    target_id: str
    predicate_id: str
    outcome: Outcome
    observed_at: str
    source_id: str
    reason_code: str = ""
    target_fingerprint: str | None = None
    duration_ms: int = 0
    detail: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not is_identifier(self.target_id):
            raise ContractError("observation: target_id is not an identifier")
        if not is_identifier(self.predicate_id):
            raise ContractError("observation: predicate_id is not an identifier")
        if not isinstance(self.outcome, Outcome):
            raise ContractError("observation: outcome is not an Outcome")
        if not _is_timestamp(self.observed_at):
            raise ContractError("observation: observed_at is not a UTC timestamp")
        if not is_identifier(self.source_id):
            raise ContractError("observation: source_id is not an identifier")
        if self.reason_code != "" and not is_closed_word(self.reason_code):
            raise ContractError("observation: reason_code is not a closed word")
        if self.target_fingerprint is not None and not is_identifier(self.target_fingerprint):
            raise ContractError("observation: target_fingerprint is not an identifier")
        if not is_whole_number(self.duration_ms):
            raise ContractError("observation: duration_ms is not a whole number in range")
        if not isinstance(self.detail, Mapping) or not all(
            is_identifier(key) and _primitive(value) for key, value in self.detail.items()
        ):
            raise ContractError("observation: detail holds something other than primitives")
        copied = dict(self.detail)
        oversized = ContractError("observation: detail is larger than MAX_DETAIL_BYTES")
        try:
            size = len(json.dumps(copied, separators=(",", ":"), sort_keys=True))
        except ValueError:  # an integer with more digits than Python writes out
            raise oversized from None
        if size > MAX_DETAIL_BYTES:
            raise oversized
        object.__setattr__(self, "detail", copied)  # the caller's mapping is not kept

    @property
    def conclusive(self) -> bool:
        """Whether the observation established the target's state either way."""

        return self.outcome in (Outcome.OBSERVED_HEALTHY, Outcome.OBSERVED_BROKEN)


@dataclass(frozen=True, slots=True)
class Remedy:
    """A host-registered remedy for one condition class.

    ``action_id`` names an action the host registered with the engine; the
    engine decides whether, when and under what authority it runs. After
    it runs, ``verification_predicate_id`` must observe ``expected_healthy``.
    """

    condition_class: str
    action_id: str
    verification_predicate_id: str
    expected_healthy: bool = True

    def __post_init__(self) -> None:
        for name in ("condition_class", "action_id", "verification_predicate_id"):
            if not is_identifier(getattr(self, name)):
                raise ContractError(f"remedy: {name} is not an identifier")
        if type(self.expected_healthy) is not bool:
            raise ContractError("remedy: expected_healthy is not a bool")


@runtime_checkable
class TargetAdapter(Protocol):
    """The host's knowledge of its targets: how to look, and what a broken look means.

    The engine calls every member inside a time bound and treats an
    exception, a timeout or a malformed answer as an error, never as broken.
    Members must be fast, read-only and safe to call from a forked child:
    open what they need when they are called, and start no threads.
    """

    @property
    def observation_timeout_seconds(self) -> float:
        """How long one look may take: above zero, at most a day; the engine may allow less."""
        ...

    def observe(self, target_id: str, predicate_id: str) -> Observation:
        """A fresh observation of one predicate on one target."""
        ...

    def target_fingerprint(self, target_id: str) -> str:
        """A stable identifier of what the target currently is."""
        ...

    def desired_revision(self, target_id: str) -> int:
        """The target's desired-state revision; 0 when the host has none."""
        ...

    def select_remedy(self, target_id: str, condition_class: str) -> Remedy | None:
        """The registered remedy for a condition, or ``None`` (detection only)."""
        ...

    def condition_class(self, observation: Observation) -> str:
        """The durable condition class of a broken observation."""
        ...


@dataclass(frozen=True, slots=True)
class Watch:
    """One look the engine owes a target on cadence: predicate P of target T, every N seconds.

    A monitor declares its complete set of watches; the engine decides when each
    look is due and what a broken answer means. A watch grants nothing: it never
    authorizes a remedy. ``interval_seconds`` is explicit (no default), finite,
    and between 1 second and one day; the engine may refuse an interval its
    deployment does not allow.
    """

    target_id: str
    predicate_id: str
    interval_seconds: float

    def __post_init__(self) -> None:
        if not is_identifier(self.target_id) or not is_identifier(self.predicate_id):
            raise ContractError("watch: target_id and predicate_id must be identifiers")
        interval = self.interval_seconds
        refused = ContractError("watch: interval_seconds must be 1 to 86400 seconds")
        if isinstance(interval, bool) or not isinstance(interval, int | float):
            raise refused
        try:
            seconds = float(interval)
        except OverflowError:
            raise refused from None
        if not math.isfinite(seconds) or not 1.0 <= seconds <= 86400.0:
            raise refused
        object.__setattr__(self, "interval_seconds", seconds)


class SinkOutcome(StrEnum):
    """A sink's answer to one offer."""

    ACCEPTED = "accepted"
    """Delivered (or already delivered) to at least one recipient."""
    REFUSED = "refused"
    """Can never be delivered (every recipient refused); not retried."""
    FAILED = "failed"
    """Not delivered this time; the engine offers it again later."""


_NOTICE_FIELDS: Final = (
    "notification_id",
    "work_id",
    "attention_kind",
    "incident_id",
    "desired_revision",
    "target_id",
    "decision_state",
    "reason_code",
    "recovery_kind",
    "attempt",
    "settled_at",
)


@dataclass(frozen=True, slots=True)
class AttentionNotice:
    """What the engine offers a sink: closed words, identifiers and timestamps only.

    ``settled_at`` is when the decision settled, and ``None`` while it has not.
    """

    notification_id: str
    work_id: str
    attention_kind: str
    incident_id: str
    desired_revision: int
    target_id: str
    decision_state: str
    reason_code: str | None
    recovery_kind: str | None
    attempt: int
    settled_at: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.notification_id, str) or not NOTIFICATION_ID.fullmatch(
            self.notification_id
        ):
            raise ContractError("notice: notification_id is not a notification identifier")
        for name in ("work_id", "incident_id", "target_id"):
            if not is_identifier(getattr(self, name)):
                raise ContractError(f"notice: {name} is not an identifier")
        for name in ("attention_kind", "decision_state"):
            if not is_closed_word(getattr(self, name)):
                raise ContractError(f"notice: {name} is not a closed word")
        for name in ("reason_code", "recovery_kind"):
            value = getattr(self, name)
            if value is not None and not is_closed_word(value):
                raise ContractError(f"notice: {name} is not a closed word")
        for name in ("desired_revision", "attempt"):
            if not is_whole_number(getattr(self, name)):
                raise ContractError(f"notice: {name} is not a whole number in range")
        if self.settled_at is not None and not _is_timestamp(self.settled_at):
            raise ContractError("notice: settled_at is not a UTC timestamp")

    @classmethod
    def from_payload(cls, payload: object) -> AttentionNotice:
        """The notice in any payload with the contract's fields.

        Accepts this class, a mapping, an object with a ``safe_record()``
        method returning one (the engine's payload), or an object with the
        fields as attributes. Raises :class:`ContractError` otherwise.
        """

        if isinstance(payload, AttentionNotice):
            return payload
        record: Any = payload
        safe = getattr(payload, "safe_record", None)
        if callable(safe):
            record = safe()
        values: dict[str, Any]
        if isinstance(record, Mapping):
            values = {name: record.get(name) for name in _NOTICE_FIELDS}
        else:
            values = {name: getattr(record, name, None) for name in _NOTICE_FIELDS}
        return cls(**values)

    def record(self) -> dict[str, object]:
        """The notice as a plain mapping."""

        return {name: getattr(self, name) for name in _NOTICE_FIELDS}


@runtime_checkable
class AttentionSink(Protocol):
    """A host transport for attention notices.

    ``offer`` runs inside the engine's time bound, in a child process. It
    returns a :class:`SinkOutcome` value; anything else, an exception or a
    timeout counts as ``failed`` and is offered again later.
    """

    def offer(self, payload: Any) -> str:
        """Deliver one notice; answer ``accepted``, ``refused`` or ``failed``."""
        ...


AUTHORIZER_ID: Final = re.compile(r"[a-z](?:[a-z0-9]|-(?=[a-z0-9])){0,31}")
"""Who decided an operator act: a short lowercase label of at most 32 characters (no uppercase,
underscore, dot or colon), the only shape the engine records as attribution."""

ACTOR_KINDS: Final = frozenset({"human", "service"})
"""What kind of actor asked (the question's ``actor_id``): an accountable person, or a service the
host holds accountable on somebody's behalf."""

RESERVED_AUTHORIZER_PREFIX: Final = "sdk-"
"""The SDK's own attributions (its declared-watch decisions, the refusal of an invalid answer) start
with this; an :class:`OperatorDecision` may not, so a host decision is never mistaken for one."""


@dataclass(frozen=True, slots=True)
class OperatorDecision:
    """Your answer to one operator act: whether this actor may do it, and who decided.

    ``authorizer_id`` names the authority that decided (your policy, your on-call
    rota), never the person: the person is the ``actor_id`` the question carries.
    It must match :data:`AUTHORIZER_ID`, be at most 32 characters, and not start
    with :data:`RESERVED_AUTHORIZER_PREFIX`, so that it can be recorded and shown
    without carrying anything else. ``actor_kind`` is the kind of the actor who
    asked. Explain a refusal in your own audit log; nothing here carries free text.
    """

    authorized: bool
    authorizer_id: str
    actor_kind: str = "human"

    def __post_init__(self) -> None:
        if type(self.authorized) is not bool:
            raise ContractError("OperatorDecision.authorized must be a bool")
        if (
            not isinstance(self.authorizer_id, str)
            or len(self.authorizer_id) > 32
            or not AUTHORIZER_ID.fullmatch(self.authorizer_id)
        ):
            raise ContractError("OperatorDecision.authorizer_id must be a short lowercase label")
        if self.authorizer_id.startswith(RESERVED_AUTHORIZER_PREFIX):
            raise ContractError("OperatorDecision.authorizer_id may not start with 'sdk-'")
        if not isinstance(self.actor_kind, str) or self.actor_kind not in ACTOR_KINDS:
            raise ContractError("OperatorDecision.actor_kind must be 'human' or 'service'")


# The four operator-act authorizers. The engine asks one while it performs that operator act, and
# waits for the answer: answer promptly from your own state, never by waiting on a person or a
# network call that can hang. A method that raises makes the act fail with nothing done.


@runtime_checkable
class RetirementAuthorizer(Protocol):
    """Decides whether an actor may retire one of the engine's decisions about a target."""

    def authorize_retirement(
        self, *, actor_id: str, target_id: str, work_id: str
    ) -> OperatorDecision: ...


@runtime_checkable
class AcknowledgementAuthorizer(Protocol):
    """Decides whether an actor may acknowledge an attention notice about a target."""

    def authorize_acknowledgement(
        self, *, actor_id: str, target_id: str, work_id: str
    ) -> OperatorDecision: ...


@runtime_checkable
class ClearanceAuthorizer(Protocol):
    """Decides whether an actor may clear a remedy's recorded failure on a target."""

    def authorize_clearance(
        self, *, actor_id: str, target_id: str, work_id: str
    ) -> OperatorDecision: ...


@runtime_checkable
class InventoryConfirmationAuthorizer(Protocol):
    """Decides whether to apply a retirement of more watches at once than the bound allows.

    ``source_id`` names the inventory source whose watches would go. A monitor
    should confirm only its own source (:func:`apexai_devops_sdk.engine.watch_source_id`
    of its controller id): confirming another source applies another monitor's
    removals.
    """

    def authorize_inventory_retirement(
        self, *, actor_id: str, source_id: str, inventory_generation: int, retirement_count: int
    ) -> OperatorDecision: ...
