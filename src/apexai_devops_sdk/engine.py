"""The bridge to the DevOps engine, used at run time where the engine is present.

Everything else in this SDK is engine-neutral. This module converts SDK
values into the engine's own types through the engine's public host
interface, and builds the engine's host wiring for a monitor. It contains no
engine code: it imports the engine lazily, when a function here is called,
and raises :class:`EngineUnavailable` if the engine is absent.

The engine is proprietary, runs only in environments ApexAi operates, and is
not distributed with this SDK or otherwise.

Typical use, in a host distribution's ``runtime`` entry point::

    from apexai_devops_sdk.engine import read_only_host_wiring

    def runtime():
        adapter = ComposeHealthAdapter({...})
        return read_only_host_wiring(
            adapter, controller_id=os.environ["MY_CONTROLLER_ID"], policy_revision="r1"
        )
"""

from __future__ import annotations

import importlib
import re
import secrets
from collections.abc import Iterable, Mapping
from types import ModuleType
from typing import Any, Final

from apexai_devops_sdk._bounded import bounded_seconds
from apexai_devops_sdk.contract import (
    MAX_INTEGER,
    AcknowledgementAuthorizer,
    AttentionSink,
    ClearanceAuthorizer,
    ContractError,
    InventoryConfirmationAuthorizer,
    Observation,
    OperatorDecision,
    Outcome,
    Remedy,
    RetirementAuthorizer,
    TargetAdapter,
    Watch,
    is_identifier,
    is_whole_number,
)

CONTROLLER_ID: Final = re.compile(r"ctl_[0-9a-f]{32}")
"""A monitor's machine identity: ``ctl_`` and 32 lower-case hex digits."""

_OBSERVATION = "apexai_ops.control.observation"
_AUTHORITY = "apexai_ops.control.authority"
_REGISTRY = "apexai_ops.modules.registry"
_WIRING = "apexai_ops.runtime.wiring"
_INVENTORY = "apexai_ops.control.inventory"
_REARM = "apexai_ops.control.rearm"
_SUPERVISION = "apexai_ops.control.supervision"

WATCH_SOURCE_PREFIX: Final = "sdk-"
"""Each monitor's watches come from its own inventory source: ``sdk-`` and the last 28
hex digits of its controller id (32 characters, the engine's limit). Stable across
restarts, so the engine applies a changed set as the same source's update; another
monitor's set is another source, whose removals the engine never applies without
confirmation."""

WATCH_AUTHORIZER_ID: Final = "sdk-declared-watches"
"""Who decided a declared watch, as the engine records it: the monitor's own list."""


class EngineUnavailable(RuntimeError):
    """The DevOps engine (or the part of its host interface needed) is not present."""


def _module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as missing:
        if missing.name is not None and (
            name == missing.name or name.startswith(f"{missing.name}.")
        ):
            raise EngineUnavailable("the DevOps engine's host interface is not installed") from None
        raise EngineUnavailable("the DevOps engine is installed but failed to import") from missing
    except ImportError as broken:
        raise EngineUnavailable("the DevOps engine is installed but failed to import") from broken


def engine_available(*, watches: bool = False, authorizers: Iterable[str] = ()) -> bool:
    """Whether the parts of the engine's host interface a monitor uses can be imported.

    With ``watches=True``, also the parts that declared watches need (an older
    engine has the rest, and :func:`read_only_host_wiring` refuses it watches).
    ``authorizers`` names operator-act slots (keys of
    :data:`OPERATOR_AUTHORIZER_SLOTS`) the monitor will give; each must exist in
    this engine's wiring.
    """

    wanted = tuple(authorizers)
    unknown = [
        slot
        for slot in wanted
        if not isinstance(slot, str) or slot not in OPERATOR_AUTHORIZER_SLOTS
    ]
    if unknown:
        named = ", ".join(repr(slot) for slot in unknown)
        raise ContractError(f"engine: not an operator-act authorizer: {named}")
    names: tuple[str, ...] = (_OBSERVATION, _AUTHORITY, _REGISTRY, _WIRING)
    if watches:
        names += (_INVENTORY, _REARM, _SUPERVISION)
    if wanted:
        names += (_REARM,)
    try:
        for name in names:
            _module(name)
    except EngineUnavailable:
        return False
    wiring = _module(_WIRING)
    slots = _wiring_fields(wiring)
    if any(slot not in slots for slot in wanted):
        return False
    return not watches or _reconciles_watches(wiring)


def _wiring_fields(wiring: ModuleType) -> Any:
    return getattr(getattr(wiring, "HostWiring", None), "__dataclass_fields__", {})


def _reconciles_watches(wiring: ModuleType) -> bool:
    return "watch_inventory" in _wiring_fields(wiring)


def watch_source_id(controller_id: str) -> str:
    """The inventory source of the monitor ``controller_id``'s declared watches."""

    if not CONTROLLER_ID.fullmatch(controller_id):
        raise ContractError("engine: controller_id must be ctl_ and 32 hex digits")
    return WATCH_SOURCE_PREFIX + controller_id[-28:]


def to_engine_observation(observation: Observation) -> Any:
    """The engine's observation for an SDK :class:`~apexai_devops_sdk.contract.Observation`."""

    if not isinstance(observation, Observation):
        raise ContractError("engine: observe must return an Observation")
    engine = _module(_OBSERVATION)
    return engine.TargetObservation(
        target_id=observation.target_id,
        predicate_id=observation.predicate_id,
        outcome=engine.ObservationOutcome(observation.outcome.value),
        observed_at=observation.observed_at,
        source_id=observation.source_id,
        reason_code=observation.reason_code,
        target_fingerprint=observation.target_fingerprint,
        duration_ms=observation.duration_ms,
        detail=dict(observation.detail),
    )


def to_engine_remedy(remedy: Remedy | None) -> Any:
    """The engine's remedy selection for an SDK :class:`~apexai_devops_sdk.contract.Remedy`."""

    if remedy is None:
        return None
    if not isinstance(remedy, Remedy):
        raise ContractError("engine: select_remedy must return a Remedy or None")
    engine = _module(_OBSERVATION)
    return engine.RemedySelection(
        condition_class=remedy.condition_class,
        action_id=remedy.action_id,
        verification_predicate_id=remedy.verification_predicate_id,
        expected_healthy=remedy.expected_healthy,
    )


def from_engine_observation(value: Any) -> Observation:
    """An SDK observation for one the engine hands back (to ``condition_class``).

    A ``detail`` the SDK contract cannot carry is dropped rather than refused:
    the condition class depends on the predicate, never on free text.
    """

    outcome = getattr(value, "outcome", None)
    try:
        converted = Outcome(str(getattr(outcome, "value", outcome)))
    except ValueError:
        raise ContractError("engine: the observation's outcome is not a contract Outcome") from None
    fields: dict[str, Any] = {
        "target_id": getattr(value, "target_id", None),
        "predicate_id": getattr(value, "predicate_id", None),
        "outcome": converted,
        "observed_at": getattr(value, "observed_at", None),
        "source_id": getattr(value, "source_id", None),
        "reason_code": getattr(value, "reason_code", "") or "",
        "target_fingerprint": getattr(value, "target_fingerprint", None),
        "duration_ms": getattr(value, "duration_ms", 0),
    }
    detail = getattr(value, "detail", None)
    if isinstance(detail, Mapping):
        try:
            return Observation(**fields, detail=dict(detail))
        except ContractError:
            pass
    return Observation(**fields)


class EngineTargetAdapter:
    """An SDK :class:`~apexai_devops_sdk.contract.TargetAdapter` as the engine's adapter.

    Each call goes to the SDK adapter, and its answer is converted to the
    engine's type. Holds nothing but the adapter, so it is as fork-safe as
    the adapter is.
    """

    def __init__(self, adapter: TargetAdapter) -> None:
        if not isinstance(adapter, TargetAdapter):
            raise ContractError("engine: the adapter does not implement TargetAdapter")
        self._adapter = adapter

    @property
    def adapter(self) -> TargetAdapter:
        return self._adapter

    @property
    def observation_timeout_seconds(self) -> float:
        timeout = bounded_seconds(self._adapter.observation_timeout_seconds)
        if timeout is None:
            raise ContractError(
                "engine: observation_timeout_seconds must be above zero and at most one day"
            )
        return timeout

    def observe(self, target_id: str, predicate_id: str) -> Any:
        return to_engine_observation(self._adapter.observe(target_id, predicate_id))

    def target_fingerprint(self, target_id: str) -> str:
        fingerprint = self._adapter.target_fingerprint(target_id)
        if not is_identifier(fingerprint):
            raise ContractError("engine: target_fingerprint must return an identifier")
        return fingerprint

    def desired_revision(self, target_id: str) -> int:
        revision = self._adapter.desired_revision(target_id)
        if not is_whole_number(revision):
            raise ContractError("engine: desired_revision must return a whole number in range")
        return revision

    def select_remedy(self, target_id: str, condition_class: str) -> Any:
        return to_engine_remedy(self._adapter.select_remedy(target_id, condition_class))

    def condition_class(self, observation: Any) -> str:
        return self._adapter.condition_class(from_engine_observation(observation))


class _DeclaredWatchAuthorizer:
    """The engine's watch authorizer for a monitor's own declared set.

    It authorizes only the monitor's own machine actor: to declare exactly the
    declared watches, and to retire a watch that is not declared. The engine
    asks about retirement only for the store's watches missing from this
    monitor's snapshot. It applies such retirements without confirmation only
    from the source it accepted, and only when all of them fit within the
    retirement bound; otherwise it applies none and keeps them for a
    confirmation, which only ``inventory_confirmation_authorizer`` can give.
    Every other actor, and every other act, is refused.
    """

    def __init__(self, controller_id: str, declared: frozenset[tuple[str, str]]) -> None:
        self._controller = controller_id
        self._declared = declared
        self._rearm = _module(_REARM)

    def authorize_watch(
        self, *, actor_id: str, target_id: str, detection_predicate_id: str, act: Any
    ) -> Any:
        key = (str(target_id), str(detection_predicate_id))
        verb = str(getattr(act, "value", act))
        allowed = actor_id == self._controller and (
            (verb == "declare" and key in self._declared)
            or (verb == "retire" and key not in self._declared)
        )
        return self._rearm.RearmDecision(
            authorized=allowed, authorizer_id=WATCH_AUTHORIZER_ID, actor_kind="service"
        )


INVALID_ANSWER_AUTHORIZER_ID: Final = "sdk-invalid-answer"
"""The attribution of a refusal the bridge makes for you: your authorizer answered something
that is not an :class:`~apexai_devops_sdk.contract.OperatorDecision`."""


def _engine_decision(rearm: ModuleType, decision: object) -> Any:
    """Your decision in the engine's type; anything that is not an OperatorDecision refuses."""

    if type(decision) is not OperatorDecision:
        return rearm.RearmDecision(
            authorized=False, authorizer_id=INVALID_ANSWER_AUTHORIZER_ID, actor_kind="service"
        )
    return rearm.RearmDecision(
        authorized=decision.authorized,
        authorizer_id=decision.authorizer_id,
        actor_kind=decision.actor_kind,
    )


class _BridgedRetirement:
    def __init__(self, host: RetirementAuthorizer) -> None:
        self._host = host
        self._rearm = _module(_REARM)

    def authorize_retirement(self, *, actor_id: str, target_id: str, work_id: str) -> Any:
        answer = self._host.authorize_retirement(
            actor_id=actor_id, target_id=target_id, work_id=work_id
        )
        return _engine_decision(self._rearm, answer)


class _BridgedAcknowledgement:
    def __init__(self, host: AcknowledgementAuthorizer) -> None:
        self._host = host
        self._rearm = _module(_REARM)

    def authorize_acknowledgement(self, *, actor_id: str, target_id: str, work_id: str) -> Any:
        answer = self._host.authorize_acknowledgement(
            actor_id=actor_id, target_id=target_id, work_id=work_id
        )
        return _engine_decision(self._rearm, answer)


class _BridgedClearance:
    def __init__(self, host: ClearanceAuthorizer) -> None:
        self._host = host
        self._rearm = _module(_REARM)

    def authorize_clearance(self, *, actor_id: str, target_id: str, work_id: str) -> Any:
        answer = self._host.authorize_clearance(
            actor_id=actor_id, target_id=target_id, work_id=work_id
        )
        return _engine_decision(self._rearm, answer)


class _BridgedInventoryConfirmation:
    def __init__(self, host: InventoryConfirmationAuthorizer) -> None:
        self._host = host
        self._rearm = _module(_REARM)

    def authorize_inventory_retirement(
        self, *, actor_id: str, source_id: str, inventory_generation: int, retirement_count: int
    ) -> Any:
        answer = self._host.authorize_inventory_retirement(
            actor_id=actor_id,
            source_id=source_id,
            inventory_generation=inventory_generation,
            retirement_count=retirement_count,
        )
        return _engine_decision(self._rearm, answer)


OPERATOR_AUTHORIZER_SLOTS: Final[dict[str, tuple[type, str, type]]] = {
    "retirement_authorizer": (RetirementAuthorizer, "authorize_retirement", _BridgedRetirement),
    "acknowledgement_authorizer": (
        AcknowledgementAuthorizer,
        "authorize_acknowledgement",
        _BridgedAcknowledgement,
    ),
    "clearance_authorizer": (ClearanceAuthorizer, "authorize_clearance", _BridgedClearance),
    "inventory_confirmation_authorizer": (
        InventoryConfirmationAuthorizer,
        "authorize_inventory_retirement",
        _BridgedInventoryConfirmation,
    ),
}
"""Each operator-act authorizer the wiring passes on: its protocol, its one method, its bridge."""


def _operator_authorizers(given: Mapping[str, object]) -> dict[str, object]:
    """Check each authorizer the host gave against its protocol; ``ContractError`` otherwise."""

    checked: dict[str, object] = {}
    for slot, host in given.items():
        if host is None:
            continue
        protocol, method, _bridge = OPERATOR_AUTHORIZER_SLOTS[slot]
        if (
            isinstance(host, type)
            or not isinstance(host, protocol)
            or not callable(getattr(host, method, None))
        ):
            raise ContractError(f"engine: {slot} must be an instance with a callable {method}")
        checked[slot] = host
    return checked


class _DeclaredWatchInventory:
    """The monitor's declared watches as one complete snapshot, read once at start."""

    def __init__(self, watches: tuple[Watch, ...], source_id: str) -> None:
        self._source = source_id
        self._items = tuple(
            sorted((w.target_id, w.predicate_id, float(w.interval_seconds)) for w in watches)
        )
        self._inventory = _module(_INVENTORY)
        self._supervision = _module(_SUPERVISION)

    def snapshot(self) -> Any:
        return self._inventory.WatchInventorySnapshot(
            source_id=self._source,
            # Fresh per read: the engine refuses a token an earlier reconciliation presented.
            # A short lowercase label (at most 32 characters), as the engine's
            # durable-identifier rule requires.
            complete_snapshot_token=f"snap-{secrets.token_hex(12)}",
            declared_watches=self._items,
            page_count=1,
            pages_received=1,
            set_digest=self._supervision.inventory_set_digest(self._items),
        )


def read_only_host_wiring(
    adapter: TargetAdapter,
    *,
    controller_id: str,
    policy_revision: str,
    attention_sink: AttentionSink | None = None,
    watches: Iterable[Watch] | None = None,
    max_unconfirmed_retirements: int = 1,
    retirement_authorizer: RetirementAuthorizer | None = None,
    acknowledgement_authorizer: AcknowledgementAuthorizer | None = None,
    clearance_authorizer: ClearanceAuthorizer | None = None,
    inventory_confirmation_authorizer: InventoryConfirmationAuthorizer | None = None,
) -> Any:
    """The engine's host wiring for a monitor that observes and alerts, and never acts.

    Read-only at three layers: the standing policy allows no action and no
    target and is disabled; the action registry is empty; and the adapter's
    own remedies are never admitted under that policy. Raises
    :class:`ContractError` for a malformed identity, and whatever the engine
    raises for wiring it refuses.

    ``watches`` is the monitor's complete set of looks (:class:`Watch`). When
    given, the engine reconciles it once at start: it declares each watch as
    this monitor's own machine actor, and retires the watches no longer in
    the set. ``max_unconfirmed_retirements`` counts watches, not targets:
    when one start would retire more than that, the engine retires none of
    them and keeps them for a confirmation: they stay watched until
    ``inventory_confirmation_authorizer`` confirms them, and without one they
    stay watched. Set it to the number of watches declared per target.
    An empty set raises :class:`ContractError`, since the engine refuses to
    start a monitor whose set is empty. ``None`` (the default) declares no
    inventory at all, and changes no watch. Watches need
    an engine that reconciles a host's watch inventory; with an older one
    this raises :class:`EngineUnavailable`.

    The four authorizers decide operator acts on this monitor's store: retiring
    a decision, acknowledging a notice, clearing a remedy's recorded failure, and
    confirming a retirement of more watches than ``max_unconfirmed_retirements``
    (without ``inventory_confirmation_authorizer``, such a retirement waits, as
    above). Each is optional; without one, its act is refused. Each must be an
    instance whose method answers an
    :class:`~apexai_devops_sdk.contract.OperatorDecision`: any other answer is a
    refusal, and a method that raises makes the act fail with nothing done. The
    engine asks one only when an operator requests that act through a surface
    that carries it. An engine with no slot for a given authorizer raises
    :class:`EngineUnavailable` (:func:`engine_available` with ``authorizers=``
    asks first). None of them lets the monitor act on a target: the policy still
    allows nothing.
    """

    if not CONTROLLER_ID.fullmatch(controller_id):
        raise ContractError("engine: controller_id must be ctl_ and 32 hex digits")
    if not is_identifier(policy_revision):
        raise ContractError("engine: policy_revision must be an identifier")
    if attention_sink is not None and not isinstance(attention_sink, AttentionSink):
        raise ContractError("engine: attention_sink does not implement AttentionSink")
    try:
        declared = None if watches is None else tuple(watches)
    except TypeError:
        raise ContractError("engine: watches must be an iterable of Watch values") from None
    if declared is not None and any(type(watch) is not Watch for watch in declared):
        raise ContractError("engine: watches must be Watch values")
    if declared == ():
        raise ContractError("engine: watches is empty: declare at least one, or pass None")
    keys = frozenset((w.target_id, w.predicate_id) for w in declared or ())
    if declared is not None and len(keys) != len(declared):
        raise ContractError("engine: a watch is declared twice")
    if (
        isinstance(max_unconfirmed_retirements, bool)
        or not isinstance(max_unconfirmed_retirements, int)
        or not 0 <= max_unconfirmed_retirements <= MAX_INTEGER
    ):
        raise ContractError("engine: max_unconfirmed_retirements must be a whole number")
    operators = _operator_authorizers(
        {
            "retirement_authorizer": retirement_authorizer,
            "acknowledgement_authorizer": acknowledgement_authorizer,
            "clearance_authorizer": clearance_authorizer,
            "inventory_confirmation_authorizer": inventory_confirmation_authorizer,
        }
    )
    authority = _module(_AUTHORITY)
    registry = _module(_REGISTRY)
    wiring = _module(_WIRING)
    slots = getattr(wiring.HostWiring, "__dataclass_fields__", {})
    for slot in operators:
        if slot not in slots:
            raise EngineUnavailable(f"this DevOps engine has no {slot}")
    bridged = {slot: OPERATOR_AUTHORIZER_SLOTS[slot][2](host) for slot, host in operators.items()}
    inventory: dict[str, Any] = {}
    if declared is not None:
        if not _reconciles_watches(wiring):
            raise EngineUnavailable("this DevOps engine cannot reconcile a host's watches")
        inventory = {
            "watch_authorizer": _DeclaredWatchAuthorizer(controller_id, keys),
            "watch_inventory": _DeclaredWatchInventory(declared, watch_source_id(controller_id)),
            "inventory_retirement_bound": max_unconfirmed_retirements,
        }
    return wiring.HostWiring(
        adapter=EngineTargetAdapter(adapter),
        actor=authority.MachineActor(controller_id=controller_id),
        policy=authority.AutonomyPolicy(
            policy_revision=policy_revision,
            allowed_action_ids=frozenset(),
            allowed_target_ids=frozenset(),
            enabled=False,
        ),
        registry=registry.BotExtensionRegistry(),
        attention_sink=attention_sink,
        **inventory,
        **bridged,
    )
