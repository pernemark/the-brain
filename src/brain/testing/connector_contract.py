"""The shared connector contract test kit (spec 5, D7): every connector passes it with a fake
backend.

``await run_contract(make_connector, scenario)`` applies each :class:`Step` of the scenario to the
backend, then reads ``changes`` from the last checkpoint (every page, each replayed on a fresh
connector) and checks the rules below. Any broken rule raises :class:`ContractFailure`, whose
message starts with the rule name in brackets. Messages name the rule, the scenario's own
external ids and kinds and the class the kit expected: never principals, content, an exception's
class name or text, or any other text a connector chooses.

Rules:

- ``value-type``: before anything is compared, every value a connector returns is exactly its
  contract type (``str``, not a subclass that could override ``==``; ``bool``; ``tuple``), even
  if it was altered after construction (``brain.testing.connector_contract_values``): a fetched
  item's ``title`` and ``canonical_url`` exactly ``str``, ``owner`` exactly ``str`` or ``None``,
  ``fetched_at`` exactly a ``datetime`` with a stdlib ``tzinfo``, the evidence's principals
  exactly a ``frozenset`` of exactly ``Principal``. A field deleted from the object or a read or
  iteration that raises is this rule too, never a bare error.
- ``text-value``: right after ``value-type`` and before any comparison, every text field of every
  value a connector returns passes the core's one predicate with the core's bounds
  (``brain.core.text_policy``), and no ``change_key`` starts with ``refused:``; the message names
  the field and the scenario's id, never the text.
- ``changes``: ``changes`` raises nothing.
- ``namespaces-declared``: ``principal_namespaces`` is a frozenset of valid names, none reserved.
- ``replay-changes`` / ``replay-keys``: a checkpoint replayed gives the same changes, with the
  same change keys.
- ``changes-progress``: an incomplete batch moves the checkpoint on; the pass ends.
- ``changes-complete``: every change a step made is reported, with its kind.
- ``key-unique``: two events on one item never share a change key.
- ``recreate-added``: an item seen again after its deletion is reported as ``added``.
- ``replay-earlier``: after all steps, replaying each step's starting checkpoint gives that step's
  changes again, with the same keys, before any later ones.
- ``deleted-expected``: an item a step's changes last report ``deleted`` is one the step expects
  ``deleted``, so a bogus deletion cannot skip the comparison of the item's evidence.
- ``fetch``: each changed item can be fetched (``ItemDenied`` and ``ConnectorError`` only where the
  step scripts them; ``ItemTooLarge`` only where the step lists the id in ``too_large`` or
  ``failing``).
- ``too-large``: for an id the step lists in ``too_large``, ``fetch`` raises ``ItemTooLarge``; a
  returned item or any other exception fails.
- ``live-not-gone``: ``ItemGone`` only for an item last reported deleted, never for a live one.
- ``fetch-ref`` / ``fetch-revision`` / ``content-hash`` / ``untrusted`` / ``revision-immutable``:
  a fetched item has the ref it was asked for, a non-empty revision, the hash of its content, is
  untrusted, and one revision never names two contents.
- ``deleted-not-present``: a deleted item is never fetched as present and has no evidence.
- ``evidence-valid`` / ``evidence-read-at``: ``permissions`` returns valid evidence (aware, past
  ``read_at``) or raises ``PermissionUnknown``.
- ``unknown-permission``: where the step makes evidence unknown, ``PermissionUnknown`` is raised:
  no ``public``, no default, no stale evidence.
- ``namespaces``: every principal is ``public`` or in the connector's namespaces.
- ``evidence-current``: where the step states the principals, the evidence has exactly those;
  ``PermissionUnknown`` there fails too, unless the step also scripts the evidence as unknown.
- ``denied-not-public``: an item the source denies the platform is never reported ``public``.
- ``discover``: ``discover`` returns a ``Discovery`` with unique items, each with a path, available
  ones fetchable.
- ``discover-live``: ``discover`` never lists (``available`` or ``skipped``) an item whose last
  reported change is ``deleted``; an item ``added`` again after its deletion is live.
- ``collection-agree``: for every item both report, ``discover`` and the item's last
  non-``deleted`` change name the same ``collection_id`` (``None`` on one side only fails too).
- ``change-collection``: a change's ``collection_id`` names a collection ``discover`` returns.
- ``vacuous``: a run that reported changes fetched at least one item and checked at least one
  piece of evidence.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field

from brain.core.connector_api import Change, Checkpoint, Connector, Source
from brain.testing import connector_contract_discovery as discovery_rules
from brain.testing import connector_contract_values as values
from brain.testing.connector_contract_checks import Checks, ContractFailure, declared

__all__ = ["ContractFailure", "ContractReport", "Scenario", "Step", "run_contract"]

MAX_PAGES = 1000


@dataclass(frozen=True)
class Step:
    """One change to the backend and what the connector must then report.

    ``expect`` maps an external id to the kind ``changes`` must report for it. ``principals`` maps
    an external id to the exact principals its evidence must hold afterwards; ``unknown`` lists ids
    whose evidence the backend cannot establish; ``denied`` and ``failing`` list ids whose fetch
    may raise ``ItemDenied`` or ``ConnectorError``; ``too_large`` lists ids whose ``fetch`` must
    raise ``ItemTooLarge`` (a connector that knows the size from metadata raises it before reading
    the content).

    For an id that is a key of ``principals`` and not in ``unknown``, ``permissions`` must return
    exactly those principals: ``PermissionUnknown`` fails (``evidence-current``). For an id in
    ``unknown``, ``PermissionUnknown`` is required (``unknown-permission``).
    """

    name: str
    apply: Callable[[], object]
    expect: Mapping[str, str] = field(default_factory=dict)
    principals: Mapping[str, frozenset[str]] = field(default_factory=dict)
    unknown: frozenset[str] = frozenset()
    denied: frozenset[str] = frozenset()
    failing: frozenset[str] = frozenset()
    too_large: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Scenario:
    source: Source
    steps: Sequence[Step]


@dataclass(frozen=True)
class ContractReport:
    """What the run exercised, so a test can tell a vacuous pass from a real one."""

    steps: int
    changes: int
    kinds: frozenset[str]
    fetched: int
    evidence: int
    permission_unknown: int
    discovered: int
    left_deleted: int  # items whose last reported change is ``deleted`` at the end of the run
    too_large: int  # ``ItemTooLarge`` answers seen where the step lists the id in ``too_large``


def _signature(changes: Sequence[Change]) -> list[tuple[str, str, str | None, str | None]]:
    return [(c.kind, c.external_id, c.path, c.source_revision) for c in changes]


async def _changes(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
) -> tuple[tuple[Change, ...], Checkpoint, bool]:
    """One ``changes`` call on a fresh connector, its result checked for exact types and text
    first."""
    try:
        batch = await make_connector().changes(source, checkpoint)
    except Exception:
        raise ContractFailure("changes", "changes raised an exception") from None
    changes, next_checkpoint, complete = values.change_batch(batch)
    values.batch_text(changes, next_checkpoint, named)
    return changes, next_checkpoint, complete


async def _read_all(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
) -> list[Change]:
    """Every change since ``checkpoint``, without the per-page replay."""
    found: list[Change] = []
    for _ in range(MAX_PAGES):
        changes, next_checkpoint, complete = await _changes(
            make_connector, source, checkpoint, named
        )
        found.extend(changes)
        if complete:
            return found
        checkpoint = next_checkpoint
    raise ContractFailure("changes-progress", f"no complete batch in {MAX_PAGES} pages")


async def _check_replay_earlier(
    make_connector: Callable[[], Connector],
    source: Source,
    history: Sequence[tuple[Checkpoint | None, list[Change]]],
    named: frozenset[str],
) -> None:
    for start, changes in history:
        replayed = (await _read_all(make_connector, source, start, named))[: len(changes)]
        if _signature(replayed) != _signature(changes) or [c.change_key for c in replayed] != [
            c.change_key for c in changes
        ]:
            raise ContractFailure(
                "replay-earlier", "an earlier checkpoint replayed after later events differs"
            )


async def _drain(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
) -> tuple[list[Change], Checkpoint | None]:
    """Every change since ``checkpoint``, each page replayed on a fresh connector."""
    found: list[Change] = []
    for _ in range(MAX_PAGES):
        changes, next_checkpoint, complete = await _changes(
            make_connector, source, checkpoint, named
        )
        replay, _, _ = await _changes(make_connector, source, checkpoint, named)
        if _signature(changes) != _signature(replay):
            raise ContractFailure("replay-changes", "a replayed checkpoint gave other changes")
        if [c.change_key for c in changes] != [c.change_key for c in replay]:
            raise ContractFailure("replay-keys", "a replayed checkpoint gave other change keys")
        found.extend(changes)
        if complete:
            return found, next_checkpoint
        if checkpoint is not None and next_checkpoint.value == checkpoint.value:
            raise ContractFailure("changes-progress", "an incomplete batch did not move on")
        checkpoint = next_checkpoint
    raise ContractFailure("changes-progress", f"no complete batch in {MAX_PAGES} pages")


def _check_expected(step: Step, changes: Sequence[Change]) -> None:
    reported = {(c.external_id, c.kind) for c in changes}
    for external_id, kind in sorted(step.expect.items()):
        if (external_id, kind) not in reported:
            raise ContractFailure(
                "changes-complete", f"step {step.name!r}: {kind} of {external_id!r} not reported"
            )


def _named(scenario: Scenario) -> frozenset[str]:
    """Every external id the scenario itself names: only these appear in a message."""
    named: set[str] = set()
    for step in scenario.steps:
        named.update(step.expect, step.principals, step.unknown, step.denied)
        named.update(step.failing, step.too_large)
    return frozenset(named)


async def _maybe_await(value: object) -> None:
    if isinstance(value, Awaitable):
        await value


async def run_contract(
    make_connector: Callable[[], Connector], scenario: Scenario
) -> ContractReport:
    """Run every rule against connectors from ``make_connector``; raise on the first broken one."""
    if not scenario.steps:
        raise ContractFailure("scenario", "a scenario needs at least one step")
    namespaces = declared(make_connector())
    checks = Checks(scenario.source, namespaces, _named(scenario))
    checkpoint: Checkpoint | None = None
    total = 0
    kinds: set[str] = set()
    history: list[tuple[Checkpoint | None, list[Change]]] = []
    for step in scenario.steps:
        await _maybe_await(step.apply())
        start = checkpoint
        changes, checkpoint = await _drain(
            make_connector, scenario.source, checkpoint, checks.named
        )
        history.append((start, changes))
        total += len(changes)
        kinds.update(c.kind for c in changes)
        checks.keys(changes)  # the structural rules first: they name the precise fault
        _check_expected(step, changes)
        last = {c.external_id: c for c in changes}
        checks.deleted_expected(step, last)
        connector = make_connector()
        for change in last.values():
            await checks.item(connector, step, change)
        for external_id in sorted((set(step.principals) | step.unknown) - set(last)):
            await checks.permissions(connector, step, external_id, deleted=False)
    final = scenario.steps[-1]
    discovered = await discovery_rules.discovery(checks, make_connector(), final)
    await _check_replay_earlier(make_connector, scenario.source, history, checks.named)
    if total and (checks.fetched == 0 or checks.evidence == 0):
        raise ContractFailure(
            "vacuous", "changes were reported but no item was fetched or no evidence checked"
        )
    return ContractReport(
        steps=len(scenario.steps),
        changes=total,
        kinds=frozenset(kinds),
        fetched=checks.fetched,
        evidence=checks.evidence,
        permission_unknown=checks.permission_unknown,
        discovered=discovered,
        left_deleted=checks.left_deleted(),
        too_large=checks.too_large,
    )
