# Changelog

All notable changes to this SDK. The format follows [Keep a Changelog](https://keepachangelog.com/),
and versions follow [Semantic Versioning](https://semver.org/) (before 1.0, a minor version may
change the API).

## 0.4.0 (2027-01-01)

The host contract version is still `1`.

### Added
- `apexai_devops_sdk.fence`: `FileFence`, a target fence kept in files on one host, built as
  `docs/design/file-fence.md` decides. `fence_capability`, `publish_fence` and `fence_floor` answer the fence's three
  questions; your commit path runs inside `committing(target_id, epoch)`, which raises `FenceStale` unless the
  epoch equals the floor and `FenceUnavailable` when the lock cannot be obtained within its wait. Both are
  `ContractError`s. Both waits are required, finite and above zero. Standard library only; it logs nothing.
- `contract.is_whole_number` and `contract.MAX_INTEGER` (2^63 - 1), the range of a contract integer.
- `testing.FakeTelegramApi`: the slow modes `drip` and `drip-body`, one byte every 0.1 seconds.
- Package metadata names Python 3.13, which CI already tested.

### Changed
- `testing.check_target_adapter` is stricter, so an adapter that passed can now fail. It makes the forked look for
  every pair of a target and a predicate, not only the first, and holds its answer to the same rules as the others
  (it used to accept any `Observation`). It asks an unknown target about every predicate, and every target about an
  unknown predicate, under names that are new at every run.
- `statusfile.read_json_status` refuses `NaN`, `Infinity` and a number too large for a float as `<prefix>_malformed`.
- `contract`: a timestamp is written in the digits 0 to 9 and names a real date and time (month 99 was accepted).
  `duration_ms`, and a notice's `desired_revision` and `attempt`, are at most `MAX_INTEGER`.
- `compose.ComposeHealthAdapter` refuses a time bound that is not finite or is longer than one day, and
  `engine.EngineTargetAdapter` and the contract checks refuse such an `observation_timeout_seconds`.
- `config.integers` takes a sign and the digits 0 to 9 only; `1_000` and the digits of other scripts were accepted.
  `telegram.TelegramAttentionSink` refuses a chat id beyond 64 bits.

### Fixed
- `telegram.TelegramAttentionSink`: the offer's deadline covers the whole exchange. An answer that arrived a byte at a
  time, or a host with several silent addresses, could hold an offer for much longer. An answer that has arrived whole
  is now believed even as the deadline passes; such a message was reported `failed` and sent again. No further chat
  is begun once the deadline has passed.
- `compose.ComposeHealthAdapter`: the health word `none` means no health check (`health_undeclared`). It made both
  predicates `state_unrecognised`, so a running container was not seen as running.
- An integer of thousands of digits is a `ContractError` in an observation's `detail`, a `ComposeService` index and a
  `FileFence` epoch, and a violation in the contract checks; each raised something else. A huge `max_bytes` no longer
  raises in `read_json_status` and `read_secret_file`.
- `examples/compose_monitor` declares its watches; it declared none, so it asked for no looks.
- `examples/custom_adapter.py` answers `unobservable` for a heartbeat that cannot be right. One from the future or in
  milliseconds read as healthy, and a huge one raised.

### Documentation
- What a deadline covers, and that it does not cover the Telegram sink's name lookup: the system's resolver takes no
  timeout.
- What the contract checks do, pair by pair.
- `docs/design/file-fence.md`: built. Two rules added while building it: the filesystem check reads only
  `/proc/self/mountinfo`, and a raise whose directory `fsync` fails after the rename answers `False` while the
  floor may already read the new epoch (never a lower one).

## 0.3.0 (2026-11-16)

### Added
- Operator acts: `contract.OperatorDecision` and four authorizer protocols, `RetirementAuthorizer`,
  `AcknowledgementAuthorizer`, `ClearanceAuthorizer` and `InventoryConfirmationAuthorizer`.
  `engine.read_only_host_wiring` takes each as an optional argument of the same name in snake case and passes it to
  the engine in the engine's own type; without one, that act is refused. An answer that is not an
  `OperatorDecision` is a refusal (`sdk-invalid-answer`), and an engine without the slot raises `EngineUnavailable`.
  The policy still allows nothing. See `docs/contract.md`, "Operator acts".

### Changed
- `read_only_host_wiring(watches=())` raises `ContractError` at once: the engine refuses to start a monitor whose
  set is empty, and now the SDK says so before it starts. `None` still declares no inventory.
- `contract.AUTHORIZER_ID` itself bounds a label to 32 characters, as its docstring said.
- `engine.engine_available()` answers `False` for an engine whose wiring module has no `HostWiring`, and raises
  `ContractError`, never `TypeError`, for an `authorizers` entry that is not a slot's name.

### Documentation
- `docs/design/file-fence.md`: the design of a file-backed target fence for a host whose state lives in files on
  one host. Decided, not built; it is built with the first product that needs it.
- How an authorizer runs: in the engine's own process, with every other act and cycle waiting on it, unbounded,
  so it answers from approvals collected beforehand and never opens the engine's state. What the inventory
  confirmation's `inventory_generation` and `retirement_count` are. See `docs/contract.md`, "Operator acts".
- A collaborator never opens the engine's database or evidence, and never reads the engine through its
  inspection interface, inside a call the engine makes to it: such a call can run in a forked child. A sink's
  `offer` follows the adapter rules too. See `docs/contract.md`.
- `max_unconfirmed_retirements` counts watches, not targets. When one start would remove more
  watches than the bound, the engine removes none of them, and they stay watched until an
  `inventory_confirmation_authorizer` confirms the removal (without one, they stay watched). The README, `docs/contract.md` and the docstrings now say so, and
  advise setting the bound to the number of watches declared per target.
- An empty watch set is not reconciled: the engine refuses to start a monitor that declares
  none. The earlier text said it stopped watching everything.
- Adapters: `UNOBSERVABLE` never raises attention, so a source that can stop answering needs a
  predicate of its own that is conclusively broken when the source is stale or gone.

## 0.2.0 (2026-11-02)

### Added
- `contract.Watch`: one look a monitor declares (target, predicate, interval of 1 s to 1 day).
- `engine.read_only_host_wiring(watches=..., max_unconfirmed_retirements=1)`: a monitor declares
  its complete set of watches (an empty set included; `None`, the default, declares none). The
  engine reconciles it once at start, as this monitor, from the monitor's own inventory source
  (`engine.watch_source_id`), and retires watches no longer declared, at most the bound without
  confirmation. Needs an engine that reconciles a host's watch inventory; an older one raises
  `EngineUnavailable`.
- `engine.engine_available(watches=True)` also checks the parts declared watches need.

### Changed
- `telegram.render`: a `repeated_failure` notice is about a decision that has not settled; it now
  reads "is still <state> after repeated failed attempts", and any other notice without
  `settled_at` reads "is <state>, not settled". Neither presents the decision as settled.

## 0.1.1 (2026-10-29)

### Fixed
- `testing.check_target_adapter` reported nothing and raised instead, on Python 3.11, for an
  adapter whose `observation_timeout_seconds` raises: Python 3.11 evaluates properties during
  `isinstance` against a runtime-checkable protocol. The property is now read first and a raise is
  reported as a violation on every supported Python. Found by this repository's CI (3.11 job).

## 0.1.0 (2026-10-29)

First release of the integration layer. Host contract version `1`.

### Added
- `contract`: `Observation`, `Outcome`, `Remedy`, `AttentionNotice`, `SinkOutcome`, the
  `TargetAdapter` and `AttentionSink` protocols, identifier and closed-word rules,
  `utc_timestamp`.
- `compose.ComposeHealthAdapter`: Docker Compose service health through the Docker Engine API.
- `statusfile.read_json_status`: a bounded, link-safe JSON status-file read that refuses a
  file others can write.
- `telegram.TelegramAttentionSink`: at-least-once, de-duplicated attention delivery to Telegram.
- `config`: settings parsing that refuses rather than guesses; owner-only secret files.
- `testing`: `assert_target_adapter` contract checks (repeat calls, the time bound, a forked
  call, synthetic broken looks), `FakeDockerDaemon`, `FakeTelegramApi`.
- `engine`: the run-time bridge to the engine and `read_only_host_wiring` for monitors.
