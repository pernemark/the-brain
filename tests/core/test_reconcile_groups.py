"""A reconcile that asks for the evidence of several items in one call (``docs/work/M12-72.md``
criteria 1, 3 to 6, 8 and 9). ``test_reconcile_groups_limited.py`` has the limit,
``test_reconcile_groups_same.py`` the comparison with a reconcile without the call.

Real PostgreSQL through the real handlers, the fake connector and store; see ``limit_support`` and
``group_support`` for the fixtures. Synthetic data only. Visibility is asked of
``brain.permissions``. The mutation a test turns red on is in its docstring.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import timedelta
from functools import partial
from typing import Any

import pytest

from brain.core.catalog import retired_reads
from brain.core.connector_api import (
    ConnectorError,
    DiscoveredItem,
    EvidenceAnswer,
    EvidenceBatch,
    FetchedItem,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    RateLimited,
    Source,
)
from brain.core.reconcile_order_calc import in_order, parts
from tests.core.engine_support import Pause, reconcile_between
from tests.core.group_support import Grouped, connector_of
from tests.core.limit_support import (
    ALL,
    ONLY_H,
    SourceLimit,
    batch,
    batch_size,
    change,
    limited_reconcile,
    refused,
    run_reconcile,
    run_sync,
)
from tests.core.retired_support import HoldRig, hold_rig
from tests.core.test_reconcile_order import JOB, TABLE, Reconcile, asset
from tests.core.text_support import Scripted

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-ASKED"
ITEMS = [f"i{n}-LIVE-CANARY-{n}" for n in range(6)]
GROUPS = [("g",), ("h",), ("g", "h"), ("k",), ("h", "k"), ("g",)]
SEEN = [ALL, ONLY_H, ALL, [], ONLY_H, ALL]  # by alice (g), bob and indexer (g and h)


async def only(hold: HoldRig, items: list[str]) -> None:
    """The rig with ``items`` alone, synced, and no call recorded."""
    hold.quietly(*(partial(hold.rig.backend.remove, i) for i in list(hold.rig.backend.items)))
    for item in items:
        hold.add(item, "B", *GROUPS[items.index(item) % len(GROUPS)])
    await hold.rig.sync()
    hold.forget_reads()
    if isinstance(hold.connector, Grouped):
        hold.connector.calls.clear()


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url, Grouped) as made:
        await only(made, ITEMS)
        yield made


async def seen(hold: HoldRig) -> list[list[str]]:
    return [await hold.seen_by(item) for item in ITEMS]


def narrow(hold: HoldRig, item: str, group: str = "h") -> None:
    hold.rig.backend.items[item].principals = (hold.rig.principal(group),)


# --- criterion 1: a connector without the call ----------------------------------------------------


async def test_a_connector_without_the_call_is_asked_item_by_item(engine_url: str) -> None:
    calls: list[tuple[str, str]] = []
    async with hold_rig(engine_url) as hold:
        assert type(hold.connector) is Scripted
        await only(hold, ITEMS)
        for method in ("fetch", "permissions"):

            async def note(item: str, method: str = method) -> None:
                calls.append((method, item))

            hold.connector.hooks[method] = note
        hold.quietly(partial(hold.edit, ITEMS[2]))
        await run_reconcile(hold, "r1")
    asked = [("permissions", item) for item in ITEMS]
    # what was fetched is read again, after the last first read and before the question (M12-104)
    assert calls == [*asked[:2], ("fetch", ITEMS[2]), *asked[2:], asked[2]]


# --- criterion 3: bound to its id -----------------------------------------------------------------


def turned(answers: list[EvidenceAnswer], hold: HoldRig) -> list[EvidenceAnswer]:
    return answers[::-1]


def one_missing(answers: list[EvidenceAnswer], hold: HoldRig) -> list[EvidenceAnswer]:
    return answers[:2] + answers[3:]


def twice_equal(answers: list[EvidenceAnswer], hold: HoldRig) -> list[EvidenceAnswer]:
    return [*answers, answers[2]]


def twice_other(answers: list[EvidenceAnswer], hold: HoldRig) -> list[EvidenceAnswer]:
    evidence = answers[0].evidence
    assert evidence is not None
    return [*answers, EvidenceAnswer(ITEMS[2], evidence)]


def not_asked(answers: list[EvidenceAnswer], hold: HoldRig) -> list[EvidenceAnswer]:
    """One item of another source, and one that nobody knows."""
    evidence = answers[0].evidence
    assert evidence is not None
    return [
        EvidenceAnswer("o1-LIVE-CANARY-7", evidence),
        *answers,
        EvidenceAnswer(CANARY, evidence),
    ]


@pytest.mark.parametrize(
    ("edit", "hidden"),
    [
        (turned, False),
        (one_missing, True),
        (twice_equal, True),
        (twice_other, True),
        (not_asked, False),
    ],
)
async def test_an_answer_counts_for_the_item_it_names(
    hold: HoldRig, caplog: pytest.LogCaptureFixture, edit: Any, hidden: bool
) -> None:
    """``ITEMS[2]`` is the one missing or doubled. Mutations: the answer taken by its place; a
    missing id takes the evidence of the one before it; the first or the last of two taken; an id
    that was not asked for written."""
    connector = connector_of(hold.rig)
    connector.edit_batch = lambda found: EvidenceBatch(edit(list(found.answers), hold))
    assert await seen(hold) == SEEN
    other = await hold.other.evidence_rows("o1-LIVE-CANARY-7")
    with caplog.at_level(logging.DEBUG):
        await run_reconcile(hold, "r1")
    assert connector.calls == [("group", *ITEMS)]

    expected = list(SEEN)
    for item, groups in zip(ITEMS, GROUPS, strict=True):
        stored = ("known", [hold.rig.principal(g) for g in groups])
        if hidden and item == ITEMS[2]:
            stored = ("unknown", [])
            expected[2] = []
        assert await hold.rig.current_evidence(item) == stored
        assert len(await hold.rig.evidence_rows(item)) == 2
    assert await seen(hold) == expected
    assert not await hold.exists(CANARY)
    assert not await hold.exists("o1-LIVE-CANARY-7")
    assert await hold.other.evidence_rows("o1-LIVE-CANARY-7") == other
    spoken = [repr(vars(record)) for record in caplog.records]
    for secret in (CANARY, "LIVE-CANARY", hold.rig.principal("")):
        assert not any(secret in text for text in spoken)


# --- criterion 4: each by itself ------------------------------------------------------------------

MANY = [f"m{n:03d}-LIVE-CANARY-{n}" for n in range(251)]


async def test_250_items_each_keep_their_own_evidence_and_time(engine_url: str) -> None:
    """One answer of the 250 breaks a rule. The item over the bound is asked by itself (criterion
    8). Mutations: one ``read_at`` for all; one item's error given to all."""
    async with hold_rig(engine_url, Grouped) as hold:
        await only(hold, MANY)
        connector = connector_of(hold.rig)
        base = hold.rig.clock()
        times = {item: base + timedelta(milliseconds=n) for n, item in enumerate(MANY)}
        hold.rig.clock.set(base + timedelta(seconds=1))
        connector.read_at = times
        bad = MANY[125]

        def edit(found: EvidenceBatch) -> EvidenceBatch:
            [answer] = [a for a in found.answers if a.external_id == bad]
            spoofed = frozenset({Principal("web:group/g")})
            object.__setattr__(answer.evidence, "principals", spoofed)
            return found

        connector.edit_batch = edit
        await run_reconcile(hold, "r1")
        assert connector.calls == [("group", *MANY[:250]), ("permissions", MANY[250])]
        rows = await hold.rig.rows(
            "SELECT a.external_id, e.status, e.principals, e.read_at FROM assets a "
            "JOIN permission_evidence e ON e.id = a.current_evidence_id "
            "WHERE a.source_id = %s AND a.deleted_at IS NULL",
            hold.rig.source_id,
        )
        found = {row[0]: tuple(row[1:]) for row in rows}
        assert set(found) == set(MANY)
        status, principals, _ = found.pop(bad)
        assert (status, principals) == ("error", [])
        for item, row in found.items():
            groups = GROUPS[MANY.index(item) % len(GROUPS)]
            assert row == ("known", [hold.rig.principal(g) for g in groups], times[item])


# --- criterion 5: after the content ---------------------------------------------------------------


async def test_the_rights_of_an_item_with_new_content_are_read_after_it(hold: HoldRig) -> None:
    """Its rights are narrowed while its content is fetched. Mutation: an item that needs a fetch
    put into the group."""
    item = ITEMS[3]
    hold.rig.backend.items[item].principals = (hold.rig.principal("g"),)
    hold.quietly(partial(hold.edit, item))
    connector = connector_of(hold.rig)

    async def between() -> None:
        assert connector.calls == [("group", *ITEMS[:3]), ("fetch", item)]
        narrow(hold, item)

    await reconcile_between(hold.rig, "fetch", between)
    assert connector.calls == [
        ("group", *ITEMS[:3]),
        ("fetch", item),
        ("permissions", item),
        ("group", *ITEMS[4:]),
        ("permissions", item),  # read again (M12-104)
    ]
    assert await hold.seen_by(item) == ONLY_H
    assert len(await hold.rig.evidence_rows(item)) == 2


# --- criterion 6: a failed call -------------------------------------------------------------------


class Boom(BaseException):
    """A ``BaseException`` of the connector's own."""


FAILURES: dict[str, Any] = {
    "ConnectorError": ConnectorError("no answer"),
    "PermissionUnknown": PermissionUnknown("unknown"),
    "another exception": RuntimeError("broken"),
    "its own BaseException": Boom(),
    "a wrong type": None,
}


def failing(hold: HoldRig, how: str, then: Callable[[], object]) -> Grouped:
    """The call reads every item, then ``then`` runs, and the call fails."""
    connector = connector_of(hold.rig)

    async def after() -> None:
        then()

    connector.hooks["group_read"] = after
    connector.fail_group = FAILURES[how]
    if connector.fail_group is None:
        connector.edit_batch = lambda found: list(found.answers)
    return connector


EACH = [("group", *ITEMS), *(("permissions", item) for item in ITEMS)]
# the items whose first read names somebody new are read again (M12-104), in one call which fails
AGAIN = (ITEMS[0], ITEMS[3], ITEMS[5])


@pytest.mark.parametrize("how", FAILURES)
async def test_nothing_of_a_failed_call_counts_and_each_item_is_asked_once(
    hold: HoldRig, how: str
) -> None:
    """Every item was readable by ``g`` in the call, and by ``h`` after it. Mutations: the answers
    of the failed call kept; no single calls after it."""
    for item in ITEMS:
        narrow(hold, item, "g")

    def narrow_all() -> None:
        for item in ITEMS:
            narrow(hold, item)

    connector = failing(hold, how, narrow_all)
    await run_reconcile(hold, "r1")
    assert connector.calls == [*EACH, ("group", *AGAIN), *(("permissions", i) for i in AGAIN)]
    for item in ITEMS:
        rows = await hold.rig.evidence_rows(item)
        assert [row[1] for row in rows[1:]] == [[hold.rig.principal("h")]]
        assert await hold.seen_by(item) == ONLY_H


# --- a connector that alters what it was given ----------------------------------------------------


class Altering(Grouped):
    """After the reads, the refs of the calls named in ``where`` get another id, path and revision:
    the id that ``to`` gives, or one that nobody knows. The group call fails if ``fail`` is set."""

    where: tuple[str, ...] = ()
    to: Mapping[str, str] = {}
    fail = False

    def _alter(self, where: str, *refs: ItemRef) -> None:
        if where in self.where:
            for ref in refs:
                object.__setattr__(ref, "external_id", self.to.get(ref.external_id, CANARY))
                object.__setattr__(ref, "path", f"docs/{CANARY}.txt")
                object.__setattr__(ref, "source_revision", CANARY)

    async def fetch(self, source: Source, item_ref: ItemRef) -> FetchedItem:
        found = await super().fetch(source, item_ref)
        self._alter("fetch", item_ref)
        return found

    async def permissions(self, source: Source, item_ref: ItemRef) -> PermissionEvidence:
        found = await super().permissions(source, item_ref)
        if not self._inside:
            self._alter("single", item_ref)
        return found

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        found = await super().permissions_of(source, refs)
        self._alter("group", *refs)
        if self.fail:
            raise ConnectorError("no answer")
        return found


@pytest.mark.parametrize("swapped", [True, False], ids=["ids swapped", "ids nobody knows"])
@pytest.mark.parametrize(
    "where",
    [("group",), ("group", "fails"), ("single", "fails"), ("group", "single", "fails"), ("fetch",)],
    ids="-".join,
)
async def test_a_ref_that_the_connector_alters_changes_nothing(
    engine_url: str, where: tuple[str, ...], swapped: bool
) -> None:
    """Every item is written once, with its own evidence, and none is taken for missing. The last
    item is a single leftover (a slice of five), and one is fetched in the last case. Mutation: the
    core's own refs handed to the connector."""
    async with hold_rig(engine_url, Altering) as hold:
        await only(hold, ITEMS)
        connector = hold.connector
        assert isinstance(connector, Altering)
        batch_size(hold, 5)
        for item, groups in zip(ITEMS, GROUPS[::-1], strict=True):
            hold.rig.backend.items[item].principals = tuple(hold.rig.principal(g) for g in groups)
        if where == ("fetch",):
            hold.quietly(partial(hold.edit, ITEMS[3]))
        connector.where, connector.fail = where, "fails" in where
        if swapped:
            connector.to = dict(zip(ITEMS, ITEMS[::-1], strict=True))
        assets = await hold.rig.one("SELECT count(*) FROM assets")
        await run_reconcile(hold, "r1")
        for item, groups in zip(ITEMS, GROUPS[::-1], strict=True):
            assert not await hold.deleted(item)
            assert len(await hold.rig.evidence_rows(item)) == 2
            wanted = ("known", [hold.rig.principal(g) for g in groups])
            assert await hold.rig.current_evidence(item) == wanted
        assert await seen(hold) == SEEN[::-1]
        assert await hold.rig.one("SELECT count(*) FROM assets") == assets
        assert not await hold.exists(CANARY)
        paths = await hold.rig.rows("SELECT path FROM assets")
        assert not any(CANARY in row[0] for row in paths)


async def test_a_renamed_ref_gives_no_item_the_wider_evidence_of_another(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a failed call, the single call for ``i4`` (``h`` and ``k``) renames its ref to ``i3``
    (``k``, seen by nobody); the next one puts the name back and meets a limit, so nothing else
    shows it. Mutation: the core's own refs handed out, and their ids read after the call."""
    connector = connector_of(hold.rig)
    connector.fail_group = ConnectorError("no answer")
    real, narrow_item, wide_item = connector.permissions, ITEMS[3], ITEMS[4]
    renamed: list[ItemRef] = []

    async def permissions(source: Source, item_ref: ItemRef) -> PermissionEvidence:
        if connector._inside:
            return await real(source, item_ref)
        if renamed:
            object.__setattr__(renamed[0], "external_id", wide_item)
            raise RateLimited(60)
        found = await real(source, item_ref)
        if item_ref.external_id == wide_item:
            object.__setattr__(item_ref, "external_id", narrow_item)
            renamed.append(item_ref)
        return found

    monkeypatch.setattr(connector, "permissions", permissions)
    counts = await limited_reconcile(hold, "r1")
    assert renamed
    assert await seen(hold) == SEEN
    assert await hold.rig.current_evidence(narrow_item) == ("known", [hold.rig.principal("k")])
    wide = [hold.rig.principal("h"), hold.rig.principal("k")]
    assert await hold.rig.current_evidence(wide_item) == ("known", wide)
    assert counts["left_out"] == 1


async def test_a_failed_call_is_logged_without_an_item_or_a_text(
    hold: HoldRig, caplog: pytest.LogCaptureFixture
) -> None:
    connector_of(hold.rig).fail_group = ConnectorError(CANARY)
    with caplog.at_level(logging.WARNING):
        await run_reconcile(hold, "r1")
    [record] = [r for r in caplog.records if r.name == "brain.core.item_reads"]
    assert vars(record)["fields"] == {
        "source_id": str(hold.rig.source_id),
        "count": len(ITEMS),
        "error": "ConnectorError",
    }
    assert not any("CANARY" in repr(vars(r)) for r in caplog.records)


@pytest.mark.parametrize(
    ("error", "status"), [(ConnectorError("no"), "error"), (PermissionUnknown("no"), "unknown")]
)
async def test_when_the_single_calls_fail_too_every_item_is_as_today(
    hold: HoldRig, error: Exception, status: str
) -> None:
    def fail() -> None:
        connector_of(hold.rig).fail_permissions.update(dict.fromkeys(ITEMS, error))

    connector = failing(hold, "ConnectorError", fail)
    await run_reconcile(hold, "r1")
    assert connector.calls == EACH
    for item in ITEMS:
        assert await hold.rig.current_evidence(item) == (status, [])
    assert await seen(hold) == [[]] * len(ITEMS)


async def test_a_limit_in_a_single_call_after_a_failed_one(hold: HoldRig) -> None:
    """The items before it have their reads, the rest is not reached."""
    limit = SourceLimit(hold)
    connector = failing(hold, "ConnectorError", lambda: limit.reset(("permissions", ITEMS[2])))
    untouched = await hold.contents(ITEMS[2:])
    counts = await limited_reconcile(hold, "r1")
    assert connector.calls == EACH[:4]
    assert counts["left_out"] == 4
    assert await hold.contents(ITEMS[2:]) == untouched
    for item in ITEMS[:2]:
        assert len(await hold.rig.evidence_rows(item)) == 2


async def test_a_limit_in_a_single_call_at_a_covered_item_does_not_fail_the_run(
    hold: HoldRig,
) -> None:
    limit = SourceLimit(hold)
    job = Reconcile(hold, limit)
    await job.attempt(None)  # every item is covered now
    connector = failing(hold, "ConnectorError", lambda: limit.reset(("permissions", ITEMS[2])))
    connector.calls.clear()
    counts = await job.attempt(None, fails=False)
    assert connector.calls == EACH[:4]
    assert counts["kept"] == 4


@pytest.mark.parametrize("where", ["in the call", "in the check"])
async def test_a_cancellation_ends_the_run_and_no_single_call_follows(
    hold: HoldRig, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector = connector_of(hold.rig)
    before = await hold.contents(ITEMS)
    pause = Pause()
    if where == "in the call":
        connector.hooks["group_read"] = pause
    else:  # a turn after every answer, and the run is cancelled in the first
        monkeypatch.setattr("brain.core.connector_rebuild.TURN_SECONDS", -1.0)
        real = asyncio.sleep

        async def sleep(delay: float) -> None:
            if delay == 0 and connector.calls and not pause.reached.is_set():
                await pause()
            await real(delay)

        monkeypatch.setattr("brain.core.connector_rebuild.asyncio.sleep", sleep)
    task = asyncio.create_task(run_reconcile(hold, "r1"))
    await asyncio.wait_for(pause.reached.wait(), 20)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert connector.calls == [("group", *ITEMS)]
    assert await hold.contents(ITEMS) == before


# --- criterion 8: bounds --------------------------------------------------------------------------


async def test_a_group_stays_in_its_slice(hold: HoldRig) -> None:
    batch_size(hold, 4)
    await run_reconcile(hold, "r1")
    assert connector_of(hold.rig).groups == [ITEMS[:4], ITEMS[4:]]


async def test_a_group_does_not_go_over_the_first_covered_item(hold: HoldRig) -> None:
    """Mutation: a group over ``covered_from``."""
    limit = SourceLimit(hold)
    job = Reconcile(hold, limit)
    early = job.created_at - timedelta(seconds=1)
    hold.connector.read_at = {i: early + timedelta(milliseconds=ITEMS.index(i)) for i in ITEMS[:3]}
    await job.attempt(None)
    connector_of(hold.rig).calls.clear()
    await job.attempt(None)
    assert connector_of(hold.rig).groups == [ITEMS[:3], ITEMS[3:]]


async def test_the_retired_question_is_asked_once_for_a_group(
    hold: HoldRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Directly before the call; one held item is not in it, and one left over is asked by
    itself."""
    await hold.retire("A")
    hold.relist(ITEMS[1], "A")  # a move: it needs a fetch, so it is asked for by itself
    hold.rig.backend.collection("C", "Collection C")
    hold.relist(ITEMS[4], "C")
    connector = connector_of(hold.rig)
    asked: list[Any] = []
    one, many = retired_reads.hold_of, retired_reads.holds_of

    async def hold_of(*args: Any, lock: bool) -> Any:
        if not lock:
            asked.append(args[2])
        return await one(*args, lock=lock)

    async def holds_of(conn: Any, source: Any, items: Any) -> Any:
        asked.append([item for item, _ in items])
        return await many(conn, source, items)

    monkeypatch.setattr(retired_reads, "hold_of", hold_of)
    monkeypatch.setattr(retired_reads, "holds_of", holds_of)
    await run_reconcile(hold, "r1")
    assert asked == [ITEMS[0], ITEMS[1], ITEMS[2:4], ITEMS[4], ITEMS[5]]
    assert connector.groups == [ITEMS[2:4]]
    assert connector.singles == [ITEMS[0], ITEMS[4], ITEMS[5], ITEMS[4]]  # fetched: twice
    assert await hold.seen_by(ITEMS[1]) == []

    await hold.retire("C")
    asked.clear()
    connector.calls.clear()
    await run_reconcile(hold, "r2")
    assert sum(isinstance(ids, list) for ids in asked) == 1
    assert ITEMS[4] not in connector.singles
    assert ITEMS[4] not in connector.groups[0]
    assert await hold.seen_by(ITEMS[4]) == []


def test_the_parts_of_a_slice() -> None:
    """Every item once, in its order. Mutations: an item that is fetched put into a group; a group
    over ``covered_from`` or over the bound."""
    listed = [DiscoveredItem(ItemRef(n, f"{n}.txt", "r1"), None, "available") for n in TABLE]
    held = {name: state for name, (state, _) in TABLE.items() if state is not None}
    dated = {held[n].id: found for n, (_, found) in TABLE.items() if found is not None}
    order = in_order(listed, held, dated, JOB)

    def names(most: int) -> list[list[str]]:
        found = parts(order.items, held, order.covered_from, most)
        return [[item.ref.external_id for item in part] for part in found]

    together = [
        [
            *("error, oldest", "unknown, old", "equal, first", "equal, second", "known, new"),
            *("a second before", "error since the job"),
        ],
        *(["to ingest since the job"], ["stale since the job"], ["failed since the job"]),
        *(["denied since the job"], ["moved since the job"], ["never held"]),
        ["no evidence"],
        ["deleted"],
        ["covered, as the job", "covered, unknown", "covered, newer"],
    ]
    assert names(250) == together
    assert names(1) == [[item.ref.external_id] for item in order.items]
    assert [len(part) for part in names(3)] == [3, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 3]
    assert parts([], held, 0) == []
    same = {f"s{n}": asset(f"s{n}") for n in range(501)}
    listed = [DiscoveredItem(ItemRef(n, f"{n}.txt", "r1"), None, "available") for n in same]
    assert [len(part) for part in parts(listed, same, 501)] == [250, 250, 1]
    assert [len(part) for part in parts(listed, same, -5)] == [250, 250, 1]
    assert [len(part) for part in parts(listed, same, 100)] == [100, 250, 151]


# --- criterion 9: changed meanwhile ---------------------------------------------------------------


@pytest.mark.parametrize("connector_cls", [Scripted, Grouped])
async def test_what_changes_during_the_call_ends_as_with_the_single_call(
    engine_url: str, connector_cls: type[Scripted]
) -> None:
    """A sync changes one item of the group, hides another and deletes a third, and an operator
    retires the collection of a fourth, after everything is read and before it is written."""
    async with hold_rig(engine_url, connector_cls) as hold:
        await only(hold, ITEMS)
        changed, hidden, deleted, retired = ITEMS[0], ITEMS[2], ITEMS[4], ITEMS[5]
        hold.rig.backend.collection("C", "Collection C")
        hold.move(retired, "C")
        await hold.rig.sync()
        hold.rig.backend.items[ITEMS[1]].principals = (hold.rig.principal("g"),)
        reads: list[str] = []

        async def between() -> None:
            content = hold.edit(changed)
            entries = [
                change(hold, changed, "k1"),
                refused(change(hold, hidden, "k2")),
                change(hold, deleted, "k3", "deleted"),
            ]
            await run_sync(hold, batch(*entries))
            assert (await hold.rig.current_revision(changed))[0] == content
            hold.rig.backend.items[deleted].deleted = True
            await hold.retire("C")
            reads.extend(hold.connector.permission_reads)

        if connector_cls is Grouped:
            await reconcile_between(hold.rig, "group_read", between)
        else:
            await _after_the_last_read(hold, between)
        assert set(ITEMS) <= set(reads)
        status, counts = await last_run_of(hold, "reconcile")
        assert status == "succeeded"
        assert (counts["skipped_concurrent"], counts["retired"]) == (3, 1)
        assert await hold.seen_by(changed) == ALL
        assert (await hold.rig.current_evidence(hidden))[0] == "error"
        assert await hold.seen_by(hidden) == []
        assert await hold.deleted(deleted)
        assert await hold.seen_by(retired) == []
        assert await hold.seen_by(ITEMS[1]) == ALL
        assert await hold.seen_by(ITEMS[3]) == []


async def last_run_of(hold: HoldRig, kind: str) -> tuple[str, dict[str, Any]]:
    found = [run for run in await hold.rig.runs() if run[0] == kind]
    return found[-1][1], found[-1][2]


async def _after_the_last_read(hold: HoldRig, between: Callable[[], Any]) -> None:
    """``reconcile_between`` at the read of the item that is read last."""
    pause, last = Pause(), 0

    async def gate(item: str) -> None:
        nonlocal last
        last += 1
        if last == len(ITEMS):
            await pause()

    hold.connector.hooks["permissions_read"] = gate
    task = asyncio.create_task(hold.rig.reconcile())
    await asyncio.wait_for(pause.reached.wait(), 20)
    del hold.connector.hooks["permissions_read"]
    await between()
    pause.release()
    await asyncio.wait_for(task, 20)
