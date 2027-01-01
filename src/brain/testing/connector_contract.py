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
- ``scenario``: besides a malformed scenario, its source must carry no known-items view of its own:
  the kit gives every connector call a view built from the changes reported so far, with the
  catalog's kind rules, applied after a page and its replay (``connector_contract_known``).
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
- ``replay-present``: only for a scenario with ``snapshot = True`` (a source that observes only its
  present state, such as a web crawl or a file share's pass walk), where it takes the place of
  ``replay-earlier``. After all steps, each step's starting checkpoint is read twice on fresh
  connectors. A replayed change that is not ``deleted`` must not name an id whose final kind is
  ``deleted`` and must name the id's final revision; every replayed id must be one a step
  reported (a replayed ``deleted`` is allowed for any such id); the two reads must give the same
  changes and change keys. The final state comes from the steps' reported changes: the last kind
  of each id and, unless ``deleted``, its last revision.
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
- ``deleted-not-present``: ``fetch`` of a deleted item raises ``ItemGone``, or ``ItemDenied`` where
  the step lists the id in ``denied``; it is never fetched as present and has no evidence.
- The ref ``permissions`` gets is the engine's: a reported change's own ``ref`` (id, path and
  revision, a ``deleted`` change's too); for an id a step states in ``principals`` or ``unknown``
  without reporting it, the ref of its last reported change that was not ``deleted``; for an id
  never reported so, ``ItemRef(external_id)`` alone. A connector that resolves an item from its
  path answers ``PermissionUnknown`` for that bare id.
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
- ``history-named``: once a batch has named the history of a collection, every batch with entries
  of it that are not ``deleted`` and whose ``fetch`` in that step gives a link that names a commit
  names one (``brain.testing.connector_contract_links``; M12-106).
- ``listed-link``: an item ``discover`` lists with a ``canonical_url`` has the one a ``fetch``
  directly after gives (only for available items; M12-106).
- ``discover-live``: ``discover`` never lists (``available`` or ``skipped``) an item whose last
  reported change is ``deleted``; an item ``added`` again after its deletion is live.
- ``collection-agree``: for every item both report, ``discover`` and the item's last
  non-``deleted`` change name the same ``collection_id`` (``None`` on one side only fails too).
- ``change-collection``: a change's ``collection_id`` names a collection ``discover`` returns.
- ``rate-limited``: only for a scenario with ``rate_limit``, the pair of calls that turns a limit of
  the whole source on and off (``brain.testing.connector_contract_limit``). After the last step,
  with the limit on, each of ``changes``, ``discover``, and ``fetch`` and ``permissions`` of a live
  item raises ``RateLimited``; with it off, the same connector instance answers all four again, as
  another connector did just before the limit. A connector whose source has such a limit must give
  the pair.
- ``evidence-together``: only for a connector with the optional ``permissions_of``
  (``brain.testing.connector_contract_group``). After each step, all items reported so far, asked
  together in three orders, have the answers they have one by one; with ``rate_limit`` on, the
  answers given beside the limit are those too. Its scenario needs a step with two items of
  different principals and one without evidence (rule ``scenario``).
- ``still-gives``, ``one-answer``, ``fetch-live``: whether the source still gives an item as it was
  read (``brain.testing.connector_contract_still``): a connector with the optional ``still_gives``
  gives every live item in its last revision and none that is deleted or of before; with
  ``Scenario.one_answer`` it gives every ref and all evidence is ``public``; without the call, a
  second ``fetch`` after a change never gives the old revision.
- ``too-large-seen``, ``ref-names``: under which name a refused size was read, and that path and
  revision settle an item's title and link for a connector with ``still_gives``
  (``brain.testing.connector_contract_names``; M12-117).
- ``settings-refused``: only for a scenario with ``refused``, a source whose configuration the
  connector refuses: every call ends in ``SettingsRefused``
  (``brain.testing.connector_contract_settings``; M12-124).
- ``vacuous``: a run that reported changes fetched at least one item and checked at least one
  piece of evidence.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from brain.core.connector_api import (
    Change,
    Checkpoint,
    Connector,
    ItemRef,
    KnownItems,
    Source,
)
from brain.testing import connector_contract_discovery as discovery_rules
from brain.testing import connector_contract_limit as limit_rules
from brain.testing.connector_contract_checks import Checks, ContractFailure, declared
from brain.testing.connector_contract_group import GroupRule
from brain.testing.connector_contract_known import KitView
from brain.testing.connector_contract_limit import LimitSwitch, maybe_await
from brain.testing.connector_contract_links import HistoryRule
from brain.testing.connector_contract_names import NameRules
from brain.testing.connector_contract_replay import (
    MAX_PAGES,
    changes_page,
    check_replay_earlier,
    check_replay_present,
    signature,
)
from brain.testing.connector_contract_scenario import ContractReport, Scenario, Step
from brain.testing.connector_contract_settings import check_refused
from brain.testing.connector_contract_still import StillRule

__all__ = ["ContractFailure", "ContractReport", "LimitSwitch", "Scenario", "Step", "run_contract"]


async def _drain(
    make_connector: Callable[[], Connector],
    source: Source,
    checkpoint: Checkpoint | None,
    named: frozenset[str],
    view: KitView,
    histories: HistoryRule,
) -> tuple[list[Change], Checkpoint | None]:
    """Every change since ``checkpoint``, each page replayed on a fresh connector."""
    found: list[Change] = []
    for _ in range(MAX_PAGES):
        changes, next_checkpoint, complete = await changes_page(
            make_connector, source, checkpoint, named, histories
        )
        replay, _, _ = await changes_page(make_connector, source, checkpoint, named)
        if signature(changes) != signature(replay):
            raise ContractFailure("replay-changes", "a replayed checkpoint gave other changes")
        if [c.change_key for c in changes] != [c.change_key for c in replay]:
            raise ContractFailure("replay-keys", "a replayed checkpoint gave other change keys")
        found.extend(changes)
        view.apply(changes)  # after the page and its replay, as the engine commits a batch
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
        named.update(step.failing, step.too_large, step.retitled)
    return frozenset(named)


async def run_contract(
    make_connector: Callable[[], Connector], scenario: Scenario
) -> ContractReport:
    """Run every rule against connectors from ``make_connector``; raise on the first broken one."""
    if not scenario.steps:
        raise ContractFailure("scenario", "a scenario needs at least one step")
    if type(scenario.snapshot) is not bool:
        raise ContractFailure("scenario", "a scenario's snapshot flag must be a bool")
    if type(scenario.one_answer) is not bool:
        raise ContractFailure("scenario", "a scenario's one_answer flag must be a bool")
    if scenario.source.known.available:
        raise ContractFailure("scenario", "a scenario's source may not carry its own known items")
    view = KitView()
    source = replace(scenario.source, known=KnownItems(scenario.source.id, view))
    namespaces = declared(make_connector())
    checks = Checks(source, namespaces, _named(scenario), view)
    group = GroupRule(checks, make_connector)
    still = StillRule(checks, make_connector, scenario.one_answer)
    histories = HistoryRule()
    names = NameRules(checks, make_connector, scenario)
    checkpoint: Checkpoint | None = None
    total = 0
    kinds: set[str] = set()
    history: list[tuple[Checkpoint | None, list[Change]]] = []
    for step in scenario.steps:
        await still.before_step()
        names.before_step()
        await maybe_await(step.apply())
        await still.after_apply()
        histories.step()
        start = checkpoint
        changes, checkpoint = await _drain(
            make_connector, source, checkpoint, checks.named, view, histories
        )
        history.append((start, changes))
        names.changes(changes)
        total += len(changes)
        kinds.update(c.kind for c in changes)
        checks.keys(changes)  # the structural rules first: they name the precise fault
        _check_expected(step, changes)
        last = {c.external_id: c for c in changes}
        checks.deleted_expected(step, last)
        connector = make_connector()
        for change in last.values():
            item = await checks.item(connector, step, change)
            if item is not None and item.canonical_url is not None:
                histories.fetched(change.external_id, item.canonical_url)
        for external_id in sorted((set(step.principals) | step.unknown) - set(last)):
            await checks.stated(connector, step, external_id)
        await group.step(step)
        await still.step(step)
        await names.step(step)
    final = scenario.steps[-1]
    discovered = await discovery_rules.discovery(checks, make_connector(), final)
    replay = check_replay_present if scenario.snapshot else check_replay_earlier
    await replay(make_connector, source, history, checks.named)
    if total and (checks.fetched == 0 or checks.evidence == 0):
        raise ContractFailure(
            "vacuous", "changes were reported but no item was fetched or no evidence checked"
        )
    limited = 0
    if scenario.rate_limit is not None:
        limited = await limit_rules.check_limit(
            checks, make_connector, scenario.rate_limit, checkpoint
        )
    if scenario.refused is not None:
        ref = next(iter(checks.ref_of.values()), ItemRef("an-item"))
        await check_refused(make_connector(), scenario.refused, ref)
    await group.end(scenario.rate_limit, final)
    await still.end(scenario.rate_limit)
    names.end()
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
        rate_limited=limited,
        together=group.answers,
        given=still.given,
        not_given=still.not_given,
        fetched_again=still.fetched_again,
    )
