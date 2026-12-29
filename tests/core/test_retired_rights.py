"""A right that the source withdraws while a collection is retired does not come back when the
collection is reinstated: ``docs/work/M12-96.md``, criteria 1 to 5.

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector and store.
Synthetic data only (``retired_support``). Visibility is asked of ``brain.permissions``. A
collection is retired only with ``collection_states``, but in the table of the comparison.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any

import pytest

from brain.core.catalog import evidence, snapshot
from brain.core.connector_api import Change
from brain.permissions import collection_states
from tests.core.engine_support import Pause
from tests.core.limit_support import ALL, ONLY_H, change, is_current, refused
from tests.core.retired_support import A1, A2_PUBLIC, B1, B2, LOOSE, NEW, HoldRig, hold_rig
from tests.core.store_refusal_support import grant, principals

pytestmark = pytest.mark.anyio

EVENTS = ("added", "changed", "renamed", "refused")  # a source reports a restored item as one
CATALOG = ("asset_changes", "asset_revisions", "coverage_items")


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


async def stored_for(hold: HoldRig, *groups: str) -> None:
    """``A1`` is stored for exactly these groups."""
    grant(hold, A1, *groups)
    await hold.rig.sync()
    status, held = await hold.rig.current_evidence(A1)
    assert (status, set(held)) == ("known", set(principals(hold, *groups)))
    hold.forget_reads()


async def reconcile_read(
    hold: HoldRig,
    item: str,
    between: Callable[[], Awaitable[None]],
    hook: str = "permissions_read",
) -> None:
    """A reconcile that has read the permissions of ``item`` and writes them after ``between``. A
    read that raises never gets to that hook, so it stops at ``permissions``, before it."""
    pause = Pause()

    async def stop(external_id: str, *_: Any) -> None:
        if external_id == item:
            await pause()

    hold.connector.hooks[hook] = stop
    task = asyncio.create_task(hold.rig.reconcile())
    try:
        await asyncio.wait_for(pause.reached.wait(), 20)
        del hold.connector.hooks[hook]
        await between()
    finally:
        pause.release()
        await asyncio.wait_for(task, 20)


async def rows(hold: HoldRig, item: str = A1) -> int:
    return len(await hold.rig.evidence_rows(item))


async def make_unreadable(hold: HoldRig) -> None:
    """``error`` evidence, as a refused entry leaves it."""
    await hold.report(refused(change(hold, A1, "refused-before")))
    assert await hold.rig.current_evidence(A1) == ("error", [])


# --- criteria 1, 4 and 5: at once, after the reconcile under way, after the next one --------------


async def test_a_right_withdrawn_while_retired_does_not_come_back(hold: HoldRig) -> None:
    """Case 1, red on main. What had no event is seen as before, with the date it had; other
    collections and the other source are untouched. Mutation: no row for a held item."""
    await stored_for(hold, "g", "h")
    others = [A2_PUBLIC, B1, B2, LOOSE]
    before = await hold.contents(others)
    elsewhere = await hold.other.current_evidence("o1-LIVE-CANARY-7")
    await hold.retire()
    grant(hold, A1, "h")
    await hold.rig.sync()
    assert hold.reads() == []
    await hold.reinstate()

    assert await hold.seen_by(A1) == []
    assert await hold.contents(others) == before
    for item in others:
        assert await hold.seen_by(item) == ALL
    assert await hold.other.current_evidence("o1-LIVE-CANARY-7") == elsewhere
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ONLY_H


async def withdrawn_and_reinstated(hold: HoldRig) -> None:
    """The collection is retired, ``g`` loses the item, a sync passes over it, a reinstatement."""
    await hold.retire()
    grant(hold, A1, "h")
    await hold.rig.sync()
    await hold.reinstate()
    assert await hold.seen_by(A1) == []


@pytest.mark.parametrize("scene", ["withdrawn", "given and taken away", "error before"])
async def test_a_reconcile_that_read_before_the_retirement_shows_nobody(
    hold: HoldRig, scene: str
) -> None:
    """Case 2, red on main. Mutations: no row for a held item; none if it is ``error`` already."""
    await stored_for(hold, *(("h",) if scene == "given and taken away" else ("g", "h")))
    if scene == "error before":
        await make_unreadable(hold)
    if scene == "given and taken away":
        hold.quietly(lambda: grant(hold, A1, "g", "h"))

    await reconcile_read(hold, A1, lambda: withdrawn_and_reinstated(hold))

    assert await hold.seen_by(A1) == []
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ONLY_H


async def test_a_second_retirement_before_the_reconcile_writes(hold: HoldRig) -> None:
    """Case 2, and the collection is retired again when the read comes to be written."""
    await stored_for(hold, "g", "h")

    async def twice() -> None:
        await withdrawn_and_reinstated(hold)
        await hold.retire()

    await reconcile_read(hold, A1, twice)
    await hold.reinstate()
    assert await hold.seen_by(A1) == []
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ONLY_H


async def test_a_reconcile_between_two_retirements(hold: HoldRig) -> None:
    """Its snapshot holds the ``error`` of the first one, so the second needs a row of its own."""
    await stored_for(hold, "g", "h")
    await hold.retire()
    grant(hold, A1, "g", "h")
    await hold.rig.sync()
    await hold.reinstate()
    assert await hold.rig.current_evidence(A1) == ("error", [])

    await reconcile_read(hold, A1, lambda: withdrawn_and_reinstated(hold))

    assert await hold.seen_by(A1) == []
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ONLY_H


async def test_a_withdrawal_that_was_read_before_the_retirement_is_not_dropped(
    hold: HoldRig,
) -> None:
    """Case 3, red on main. Mutation: the reconcile's read thrown away."""
    await stored_for(hold, "g", "h")
    hold.quietly(lambda: grant(hold, A1, "h"))

    async def retire() -> None:
        await hold.retire()

    await reconcile_read(hold, A1, retire)
    await hold.reinstate()
    assert await hold.seen_by(A1) == ONLY_H
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ONLY_H


@pytest.mark.parametrize("read_before", [False, True])
async def test_new_rights_do_not_open_the_old_content(hold: HoldRig, read_before: bool) -> None:
    """Criterion 5: the item is redacted, and then opened to more people, while it is retired."""
    await stored_for(hold, "h")

    async def opened() -> None:
        await hold.retire()
        hold.edit(A1, "redacted")
        grant(hold, A1, "g", "h")
        await hold.rig.sync()
        assert await hold.seen_by(A1) == []
        await hold.reinstate()
        assert await hold.seen_by(A1) == []

    if read_before:
        hold.quietly(lambda: grant(hold, A1, "g", "h"))
        await reconcile_read(hold, A1, opened)
        assert await hold.seen_by(A1) == []
    else:
        await opened()
    await hold.rig.reconcile()
    assert await hold.seen_by(A1) == ALL
    assert await is_current(hold, A1)


# --- criterion 2: every kind of event, once in a retirement ---------------------------------------


@pytest.mark.parametrize("kind", EVENTS)
async def test_each_kind_of_event_hides_a_held_item_once(hold: HoldRig, kind: str) -> None:
    """Mutation: a row written although one was recorded since the retirement."""

    def entry(key: str) -> Change:
        if kind == "refused":
            return refused(change(hold, A1, key))
        return change(hold, A1, key, kind)

    retired_at = await hold.retire()
    before, count = await hold.contents([A1], CATALOG), await rows(hold)
    asset = (await hold.rig.asset(A1))[:4]
    for entries in ([entry("k1"), entry("k2")], [entry("k1"), entry("k2")], [entry("k3")]):
        await hold.report(*entries)
        assert (await hold.counts())["retired"] == len(entries)
        assert await rows(hold) == count + 1
    assert await hold.rig.current_evidence(A1) == ("error", [])
    assert await hold.contents([A1], CATALOG) == before
    assert (await hold.rig.asset(A1))[:4] == asset
    assert await hold.retired_at() == retired_at
    assert hold.reads() == []

    await hold.reinstate()
    assert await hold.seen_by(A1) == []
    assert await hold.retire() > retired_at
    await hold.report(entry("k4"))
    assert await rows(hold) == count + 2


async def test_what_is_not_live_gets_no_evidence(hold: HoldRig) -> None:
    """A deletion is applied as before. Mutation: it is taken for an event."""
    tombstone = "t1-HELD-CANARY-9"
    await hold.report(Change("deleted", tombstone, "t-0"))
    assert await hold.deleted(tombstone)
    await hold.retire()
    count = await rows(hold)
    await hold.report(Change("deleted", A1, "d-1"))
    assert await hold.deleted(A1)
    assert await rows(hold) == count

    hold.add(NEW, "A", "g")
    before = await hold.contents([A1, tombstone])
    path = "docs/t.txt"
    await hold.report(
        change(hold, A1, "k1"),
        refused(change(hold, A1, "k2")),
        Change("changed", tombstone, "k3", path, "r-1", None, "A"),
        change(hold, NEW, "k4", "added"),
        refused(change(hold, NEW, "k5")),
    )
    assert (await hold.counts())["retired"] == 5
    assert await hold.contents([A1, tombstone]) == before
    assert not await hold.exists(NEW)


async def test_an_error_dated_before_the_retirement_is_not_enough(hold: HoldRig) -> None:
    """Its transaction began before the retirement and wrote after it."""
    count = await rows(hold)
    async with await hold.connect() as conn, conn.transaction():
        await conn.execute("SELECT now()")
        await hold.retire()
        state = await snapshot.lock_asset(conn, hold.rig.source_id, A1)
        assert state is not None
        await evidence.record_unreadable(conn, state.id, "error", hold.rig.clock())
    assert await rows(hold) == count + 1
    await hold.report(change(hold, A1, "k1"))
    assert await rows(hold) == count + 2


async def test_an_error_written_while_the_retire_waits_is_not_enough(hold: HoldRig) -> None:
    """Another transaction holds the collection's row, as ``hold_of`` does. Mutations, in
    ``retire``: ``now()`` for the clock; no lock before the update."""
    collection = await hold.collection_id("A")
    async with await hold.connect() as conn, await hold.connect() as other:
        async with conn.transaction():
            await conn.execute(
                "SELECT 1 FROM collections WHERE id = %s FOR NO KEY UPDATE", (collection,)
            )
            waiting = asyncio.create_task(hold.retire())
            await hold.wait_for_blocked("collections")
            state = await snapshot.lock_asset(other, hold.rig.source_id, A1)
            assert state is not None
            await evidence.record_unreadable(other, state.id, "error", hold.rig.clock())
        retired_at = await asyncio.wait_for(waiting, 20)
    assert retired_at > await recorded_at(hold)
    count = await rows(hold)
    await hold.report(change(hold, A1, "k1"))
    assert await rows(hold) == count + 1


async def recorded_at(hold: HoldRig) -> Any:
    return await hold.rig.one(
        "SELECT e.recorded_at FROM permission_evidence e JOIN assets a "
        "ON a.current_evidence_id = e.id WHERE a.external_id = %s",
        A1,
    )


async def test_the_comparison_takes_whatever_is_not_certain_for_a_no(hold: HoldRig) -> None:
    """The one direct write of ``retired_at``: only so are the two times equal. A collection whose
    row is missing is in ``test_retired_hold``. Mutations: the comparison turned round; ``>=``."""

    async def asked(item: str) -> bool:
        [(asset_id, *_)] = [await hold.rig.asset(item)]
        async with await hold.connect() as conn:
            return await evidence.hidden_since_retirement(conn, asset_id)

    async def retired_after(gap: timedelta) -> None:
        await hold.rig.rows(
            "UPDATE collections SET retired_at = %s WHERE id = %s",
            await recorded_at(hold) + gap,
            await hold.collection_id("A"),
        )

    step = timedelta(microseconds=1)
    await retired_after(-step)
    assert not await asked(A1)  # known evidence
    await make_unreadable_at_rest(hold)
    for gap, answer in ((-step, True), (0 * step, False), (step, False)):
        await retired_after(gap)
        assert await asked(A1) is answer
    await hold.reinstate()
    assert not await asked(A1)  # not retired
    assert not await asked(LOOSE)  # no collection


async def make_unreadable_at_rest(hold: HoldRig) -> None:
    async with await hold.connect() as conn:
        for item in (A1, LOOSE):
            state = await snapshot.lock_asset(conn, hold.rig.source_id, item)
            assert state is not None
            await evidence.record_unreadable(conn, state.id, "error", hold.rig.clock())


# --- criterion 3: what a reconcile has read of an item that is held at the write ------------------


@pytest.mark.parametrize(
    ("stored", "read", "status", "added", "seen"),
    [
        (("g", "h"), ("h",), "known", 1, ONLY_H),
        (("g", "h"), ("g", "h"), "known", 1, ALL),
        (("h",), ("g", "h"), "known", 1, ONLY_H),  # those in both (M12-100 decision 4 a)
        (("g",), ("h",), "error", 1, []),
        (("g", "h"), None, "unknown", 1, []),
    ],
    ids=["fewer", "the same", "more", "others", "unknown"],
)
async def test_a_read_from_before_the_retirement_only_takes_away(
    hold: HoldRig,
    stored: tuple[str, ...],
    read: tuple[str, ...] | None,
    status: str,
    added: int,
    seen: list[str],
) -> None:
    """The table of ``docs/work/M12-95.md`` decision 3. Mutation: the read recorded as it is."""
    await stored_for(hold, *stored)
    if read is None:
        hold.rig.backend.unknown.add(A1)
    else:
        hold.quietly(lambda: grant(hold, A1, *read))
    count, before = await rows(hold), await hold.contents([A1], CATALOG)

    async def retire() -> None:
        await hold.retire()

    await reconcile_read(hold, A1, retire, "permissions" if read is None else "permissions_read")
    assert (await hold.counts())["retired"] == 2
    assert await rows(hold) == count + added
    assert (await hold.rig.current_evidence(A1))[0] == status
    assert await hold.contents([A1], CATALOG) == before
    await hold.reinstate()
    assert await hold.seen_by(A1) == seen


async def test_a_reconcile_of_a_held_item_that_it_does_not_read(hold: HoldRig) -> None:
    """Nothing for it, but ``error`` evidence once in a retirement if the guard refused it.
    Mutations: a row for an item that was not read; a refused one written each time."""
    await hold.retire()
    hold.quietly(lambda: hold.edit(A1))
    before = await hold.contents([A1, A2_PUBLIC])
    await hold.rig.reconcile()
    assert await hold.contents([A1, A2_PUBLIC]) == before

    count = await rows(hold)
    hold.refuse_listing(A1)
    for _ in range(2):
        await hold.rig.reconcile()
        assert await hold.rig.current_evidence(A1) == ("error", [])
        assert await rows(hold) == count + 1
    await hold.reinstate()
    assert await hold.seen_by(A1) == []
    await hold.retire()
    await hold.rig.reconcile()
    assert await rows(hold) == count + 2


async def test_a_refused_item_retired_before_the_write(hold: HoldRig) -> None:
    """The retirement comes between the listing and the write, and no failure is recorded."""
    hold.refuse_listing(A1)
    collection = await hold.collection_id("A")

    async def retire() -> None:
        async with await hold.connect() as conn:
            assert await collection_states.retire(conn, collection) is not None

    await reconcile_read(hold, B1, retire)
    assert await hold.rig.current_evidence(A1) == ("error", [])
    assert await hold.rig.changes(A1, "failed") == []
