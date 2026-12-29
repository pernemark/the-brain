"""M12-13 criteria 1 to 7, 9 (the hold), 10 and 11: sync and reconcile leave a retired
collection's items alone. Synthetic data only (``tests/core/retired_support.py``: made-up source
and collection names, items with ``HELD-CANARY-<n>`` and ``LIVE-CANARY-<n>``); real PostgreSQL.
The tests that name M12-15 belong to ``docs/work/M12-15.md`` (criteria 4 and 7).

``docs/work/M12-13.md`` lists the mutations each test catches. The only direct SQL writes are in
:func:`test_missing_row_holds`, on a database of its own.
"""

from __future__ import annotations

import ast
import asyncio
import logging
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path

import pytest

from brain.core.connector_api import Change
from brain.core.log import JsonFormatter
from brain.core.migrate import upgrade
from brain.permissions import collection_states
from brain.testing.fake_connector import revision_of
from brain.testing.postgres import MIGRATIONS
from tests.core.coverage_support import states
from tests.core.engine_support import Pause, reconcile_between
from tests.core.retired_support import (
    A1,
    A2_PUBLIC,
    B1,
    B2,
    LOOSE,
    NEW,
    OTHER_SRC,
    HoldRig,
    ext,
    hold_rig,
)
from tests.core.text_support import NUL
from tests.test_architecture import COLUMN, rule_c, texts

pytestmark = pytest.mark.anyio

ALL = ["alice", "bob", "indexer"]
A_ITEMS = (A1, A2_PUBLIC)
CATALOG = ("asset_changes", "asset_revisions", "coverage_items")


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


async def evidence_counts(hold: HoldRig, *items: str) -> list[int]:
    return [len(await hold.rig.evidence_rows(item)) for item in items]


async def assert_held(hold: HoldRig, *items: str) -> None:
    for item in items:
        assert await hold.seen_by(item) == [], item


# ---- criterion 1: the binding test --------------------------------------------------------------


async def test_retired_state_survives_sync_and_reconcile(hold: HoldRig) -> None:
    collection = await hold.collection_id("A")
    before = await hold.collections()
    stored = await hold.retire()

    async def check() -> None:
        assert await hold.retired_at() == stored
        assert await hold.collections() == before  # no row recreated, none added
        await assert_held(hold, *A_ITEMS)
        for item in A_ITEMS:
            assert await hold.stored_in(item) == collection
        if await hold.exists(NEW):
            await assert_held(hold, NEW)

    hold.edit(A1)
    hold.rig.backend.set_permissions(A2_PUBLIC, ["public", hold.rig.principal("h")])
    hold.edit(A2_PUBLIC)
    hold.add(NEW, "A", "public")
    await hold.rig.sync()
    await check()

    await hold.rig.reconcile()
    await check()
    assert not any([await hold.deleted(item) for item in A_ITEMS])

    hold.stop_listing("A")
    await hold.rig.reconcile()
    await check()
    assert all([await hold.deleted(item) for item in A_ITEMS])  # observed (D13)

    hold.connector.edit_discovery = None
    await hold.rig.reconcile()
    await check()
    assert all([await hold.deleted(item) for item in A_ITEMS])  # a restore is a held write
    assert not await hold.exists(NEW)


# ---- criteria 2 to 4: what is held, and what is still applied -----------------------------------


async def test_sync_skips_held_items(hold: HoldRig) -> None:
    """Of an event nothing is written but ``error`` evidence (M12-96)."""
    await hold.retire()
    before = await hold.contents(A_ITEMS, CATALOG)
    evidence = await evidence_counts(hold, *A_ITEMS)
    hold.edit(A1)
    hold.rig.backend.rename(A2_PUBLIC, f"moved/{A2_PUBLIC}.txt")
    hold.add(NEW, "A", "public")
    revision = hold.edit(B1)
    await hold.rig.sync()

    # one fetch, two permission reads (M12-104); none for A
    assert hold.reads() == [B1, B1, B1]
    assert await hold.contents(A_ITEMS, CATALOG) == before
    assert await evidence_counts(hold, *A_ITEMS) == [n + 1 for n in evidence]
    assert not await hold.exists(NEW)
    counts = await hold.counts()
    assert (counts["retired"], counts["changed"]) == (3, 1)
    assert await hold.rig.current_revision(B1) == (revision, "fetched")
    assert await hold.seen_by(B1) == ALL
    assert await hold.rig.checkpoint() == str(len(hold.rig.backend.events))


async def test_held_deletions_apply(hold: HoldRig) -> None:
    third = ext("a3", 8)
    hold.add(third, "A", "g")
    await hold.rig.sync()
    collection = await hold.collection_id("A")
    stored = await hold.retire()
    revisions = await hold.contents([third], ["asset_revisions"])

    await hold.report(
        Change("changed", third, "refused-1", f"docs/{third}.txt", "r-9", NUL, "A"),
        Change("deleted", A1, "del-1"),
        Change("deleted", A2_PUBLIC, NUL),  # refused for its key, applied all the same
    )
    counts = await hold.counts()
    assert (counts["deleted"], counts["retired"]) == (2, 1)
    assert "failed" not in counts
    # The refused change of the third item left no failure record.
    assert await hold.contents([third], ["asset_revisions"]) == revisions
    assert await hold.rig.current_evidence(third) == ("error", [])  # M12-96
    assert await hold.rig.changes(third, "failed") == []

    hold.stop_listing("A")
    await hold.rig.reconcile()
    assert (await hold.counts())["deleted"] == 1
    coverage = await states(hold.rig)
    for item in (A1, A2_PUBLIC, third):
        assert await hold.deleted(item)
        assert await hold.stored_in(item) == collection
        assert item not in coverage
    assert await hold.retired_at() == stored


async def test_reconcile_refused_held_item(hold: HoldRig) -> None:
    await hold.retire()
    before = await hold.contents(A_ITEMS, CATALOG)
    other = await hold.contents([A2_PUBLIC])
    hold.refuse_listing(A1)
    await hold.rig.reconcile()
    counts = await hold.counts()
    assert counts["retired"] == 2  # the refused one and the other
    assert not {"failed", "refused", "deleted"} & set(counts)
    assert await hold.contents(A_ITEMS, CATALOG) == before
    assert await hold.rig.current_evidence(A1) == ("error", [])  # M12-96
    assert await hold.contents([A2_PUBLIC]) == other


async def test_reconcile_skips_held_items(hold: HoldRig) -> None:
    await hold.retire()
    before = await hold.contents(A_ITEMS)
    hold.quietly(lambda: hold.edit(A1), lambda: hold.edit(B1), lambda: hold.add(NEW, "A", "public"))
    await hold.rig.reconcile()

    assert not set(hold.reads()) & {*A_ITEMS, NEW}
    assert hold.connector.fetched == [B1]
    assert await hold.contents(A_ITEMS) == before
    assert not await hold.exists(NEW)
    counts = await hold.counts()
    assert (counts["retired"], counts["changed"]) == (3, 1)
    assert "deleted" not in counts
    assert await hold.seen_by(B1) == ALL
    assert await hold.seen_by(LOOSE) == ALL


# ---- criterion 5: renames and moves -------------------------------------------------------------


async def test_renamed_collection_keeps_items_held(hold: HoldRig) -> None:
    collection = await hold.collection_id("A")
    await hold.retire()
    del hold.rig.backend.collections["A"]
    hold.rig.backend.collection("A2", "Collection A2")
    for item in A_ITEMS:
        hold.move(item, "A2")
    fresh = ext("a2", 9, held=False)
    hold.add(fresh, "A2", "g")
    for run in (hold.rig.sync, hold.rig.reconcile):
        await run()
        await assert_held(hold, *A_ITEMS)
        for item in A_ITEMS:
            assert await hold.stored_in(item) == collection
            assert not await hold.deleted(item)
        assert (await hold.counts())["retired"] == 2
        assert await hold.stored_in(fresh) == await hold.collection_id("A2")
        assert await hold.seen_by(fresh) == ALL
    assert await hold.retired_at("A2") is None


async def test_moved_item_stays_held(hold: HoldRig) -> None:
    collection = await hold.collection_id("A")
    await hold.retire()
    before = await hold.contents([B1, B2])
    hold.move(A1, "B")
    await hold.rig.sync()
    assert await hold.contents([B1, B2]) == before
    await hold.rig.reconcile()
    await assert_held(hold, A1)
    assert await hold.stored_in(A1) == collection
    assert await hold.seen_by(B1) == ALL


@pytest.mark.parametrize("way", ["sync", "reconcile", "refused-sync", "refused-reconcile"])
async def test_moved_into_retired_is_hidden(hold: HoldRig, way: str) -> None:
    homes = {B2: await hold.collection_id("B"), LOOSE: None}
    await hold.retire()
    kept = ("assets", "asset_changes", "asset_revisions", "coverage_items")
    before = await hold.contents(homes, kept[1:])
    rows = {item: len(await hold.rig.evidence_rows(item)) for item in homes}
    revisions = {item: (await hold.rig.asset(item))[3] for item in homes}

    for item in homes:
        hold.quietly(partial(hold.move, item, "A"))
    title = NUL if way == "refused-sync" else None
    if way in ("sync", "refused-sync"):
        await hold.report(
            *(
                Change("changed", item, f"into-{item}", f"docs/{item}.txt", "r-9", title, "A")
                for item in homes
            )
        )
    else:
        if way == "refused-reconcile":
            hold.refuse_listing(*homes)
        await hold.rig.reconcile()

    counts = await hold.counts()
    assert counts["retired"] == (2 if "sync" in way else 4)  # reconcile lists A's own two too
    assert not {"failed", "refused", "deleted", "changed"} & set(counts)
    assert not set(hold.reads()) & set(homes)
    assert await hold.contents(homes, kept[1:]) == before
    for item, home in homes.items():
        assert len(await hold.rig.evidence_rows(item)) == rows[item] + 1
        assert await hold.rig.current_evidence(item) == ("error", [])
        assert await hold.stored_in(item) == home
        assert (await hold.rig.asset(item))[3] == revisions[item]
    await assert_held(hold, *homes)

    hold.connector.edit_discovery = None
    await hold.reinstate()
    await assert_held(hold, *homes)  # a reinstate alone shows no unread item
    await hold.rig.reconcile()
    for item in homes:
        assert await hold.stored_in(item) == await hold.collection_id("A")
        assert item in hold.connector.permission_reads
        assert await hold.seen_by(item) == ALL


async def test_renamed_items_are_new_content(hold: HoldRig) -> None:
    """The residual of decision 4: when the item ids change with the collection's, the platform
    cannot tell the old items from new ones."""
    await hold.retire()
    backend = hold.rig.backend
    del backend.collections["A"]
    backend.collection("A2", "Collection A2")
    for item in A_ITEMS:
        backend.remove(item)
    renamed = ext("r1", 1, held=False)
    hold.add(renamed, "A2", "g")
    await hold.rig.reconcile()
    assert all([await hold.deleted(item) for item in A_ITEMS])
    await assert_held(hold, *A_ITEMS)
    assert await hold.stored_in(renamed) == await hold.collection_id("A2")
    assert await hold.seen_by(renamed) == ALL


async def test_deleted_item_named_elsewhere_stays_deleted(hold: HoldRig) -> None:
    """M12-15 criterion 7: a restore would move the item out of the retired collection."""
    collection = await hold.collection_id("A")
    hold.rig.backend.delete(A1)
    await hold.rig.sync()
    await hold.retire()
    before = await hold.contents([A1])
    hold.add(A1, "B", "public")
    for run in (hold.rig.sync, hold.rig.reconcile):
        hold.forget_reads()
        await run()
        assert A1 not in hold.reads()
        assert await hold.deleted(A1)
        assert await hold.stored_in(A1) == collection
        assert await hold.contents([A1]) == before
        await assert_held(hold, A1)


async def test_retired_namesake_in_another_source_holds_nothing(hold: HoldRig) -> None:
    """M12-15 criterion 7: the other source's ``A`` is retired, this one's is not."""
    async with await hold.connect() as conn:
        other = await collection_states.find(conn, OTHER_SRC, "A")
        assert other is not None
        assert await collection_states.retire(conn, other.id) is not None
    for run in (hold.rig.sync, hold.rig.reconcile):
        revision = hold.edit(A1, f"edited for {run.__name__}")
        if run == hold.rig.reconcile:
            hold.rig.backend.events.pop()  # only the reconcile sees it
        await run()
        counts = await hold.counts()
        assert (counts["changed"], "retired" in counts) == (1, False)
        assert await hold.rig.current_revision(A1) == (revision, "fetched")
        assert await hold.seen_by(A1) == ALL


# ---- criterion 6: a retire or reinstate while the engine works ----------------------------------


async def test_retire_during_write_sync_waits_for_the_retire(hold: HoldRig) -> None:
    """(a) An uncommitted retire holds the row: the batch waits, then holds the item."""
    collection = await hold.collection_id("A")
    before = await hold.contents(A_ITEMS, CATALOG)
    hold.edit(A1)
    async with await hold.connect() as conn, conn.transaction():
        assert await collection_states.retire(conn, collection) is not None
        task = asyncio.create_task(hold.rig.sync())
        await hold.wait_for_blocked("FROM collections%FOR NO KEY UPDATE")
        assert not task.done()
        assert hold.reads() == []
    await asyncio.wait_for(task, 20)
    assert hold.reads() == []
    assert await hold.contents(A_ITEMS, CATALOG) == before
    assert await hold.rig.current_evidence(A1) == ("error", [])  # M12-96
    assert (await hold.counts())["retired"] == 1


async def test_retire_during_write_retire_waits_for_the_sync(hold: HoldRig) -> None:
    """(b) and (d) The check locks the row, so a retire waits for the batch; the batch then upserts
    the same row (``collection_of``) while the retire waits, and neither fails."""
    collection = await hold.collection_id("A")
    revision = hold.edit(A1)
    pause = Pause()
    hold.connector.hooks["fetch"] = pause
    sync = asyncio.create_task(hold.rig.sync())
    await asyncio.wait_for(pause.reached.wait(), 20)

    async def retire() -> str:
        """Retire, and read in the same transaction what the batch had committed by then."""
        async with await hold.connect() as conn, conn.transaction():
            assert await collection_states.retire(conn, collection) is not None
            cursor = await conn.execute(
                "SELECT r.source_revision FROM assets a "
                "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.external_id = %s",
                (A1,),
            )
            row = await cursor.fetchone()
            assert row is not None
            return str(row[0])

    waiting = asyncio.create_task(retire())
    try:
        await hold.wait_for_blocked("FROM collections%FOR UPDATE")
        assert not waiting.done()
        assert await hold.retired_at() is None
    finally:
        pause.release()
    await asyncio.wait_for(sync, 20)
    assert await asyncio.wait_for(waiting, 20) == revision  # after the batch's commit
    assert await hold.retired_at() is not None
    assert (await hold.counts())["changed"] == 1
    await assert_held(hold, A1)


async def test_retire_during_write_reconcile_checks_again(hold: HoldRig) -> None:
    """(c) A retire committed between ``_unit`` and ``write_unit``."""
    before = await hold.contents(A_ITEMS, CATALOG)
    hold.quietly(lambda: hold.edit(A1), lambda: hold.add(NEW, "A", "public"))

    async def retire() -> None:
        await hold.retire()

    await reconcile_between(hold.rig, "permissions_read", retire)
    assert hold.connector.fetched == [A1]  # read before the retire, and not written
    assert await hold.contents(A_ITEMS, CATALOG) == before
    assert not await hold.exists(NEW)
    assert (await hold.counts())["retired"] == 3


async def test_retire_during_write_reconcile_waits_for_the_retire(hold: HoldRig) -> None:
    """M12-15 criterion 7: the check in ``write_unit`` waits for an uncommitted retire."""
    collection = await hold.collection_id("A")
    before = await hold.contents(A_ITEMS, CATALOG)
    hold.quietly(lambda: hold.edit(A1))
    pause = Pause()
    hold.connector.hooks["permissions_read"] = pause
    task = asyncio.create_task(hold.rig.reconcile())
    await asyncio.wait_for(pause.reached.wait(), 20)
    try:
        async with await hold.connect() as conn, conn.transaction():
            assert await collection_states.retire(conn, collection) is not None
            pause.release()
            await hold.wait_for_blocked("FROM collections%FOR NO KEY UPDATE")
            assert not task.done()
    finally:
        pause.release()
    await asyncio.wait_for(task, 20)
    assert hold.connector.fetched == [A1]  # read before the retire, and not written
    assert await hold.contents(A_ITEMS, CATALOG) == before
    assert (await hold.counts())["retired"] == 2


async def test_retire_during_write_gone_item_is_deleted(hold: HoldRig) -> None:
    """Reconcile's own fetch found the item gone before the retire: an observed deletion (D13)."""
    collection = await hold.collection_id("A")
    hold.quietly(lambda: hold.edit(A1))

    async def gone_then_retired() -> None:
        hold.quietly(lambda: hold.rig.backend.delete(A1))
        await hold.retire()

    await reconcile_between(hold.rig, "fetch", gone_then_retired)
    assert await hold.deleted(A1)
    assert await hold.stored_in(A1) == collection
    assert not await hold.deleted(A2_PUBLIC)
    counts = await hold.counts()
    assert (counts["deleted"], counts["retired"]) == (1, 1)


async def test_retire_during_write_reinstated_before_the_write(hold: HoldRig) -> None:
    """(e) Held at ``_unit``, live once locked: nothing was read, so no older grant stays."""
    await hold.retire()
    hold.quietly(lambda: hold.edit(A1))
    tables = ("asset_changes", "asset_revisions", "coverage_items")
    before = await hold.contents(A_ITEMS, tables)
    rows = len(await hold.rig.evidence_rows(A1))
    # The first permission read is of a B item, after ``_unit`` judged the A items.
    await reconcile_between(hold.rig, "permissions", hold.reinstate)
    assert not set(hold.reads()) & set(A_ITEMS)
    assert await hold.contents(A_ITEMS, tables) == before
    assert len(await hold.rig.evidence_rows(A1)) == rows + 1
    assert await hold.rig.current_evidence(A1) == ("error", [])
    await assert_held(hold, *A_ITEMS)
    await hold.rig.reconcile()
    for item in A_ITEMS:
        assert await hold.seen_by(item) == ALL


# ---- criterion 7: after a reinstate -------------------------------------------------------------


async def test_reinstate_then_reconcile_moves(hold: HoldRig) -> None:
    """M12-15 criterion 4: a held move with nothing else changed is applied after a reinstate."""
    await hold.retire()
    hold.relist(A1, "B")
    await hold.rig.reconcile()
    assert await hold.stored_in(A1) == await hold.collection_id("A")
    await assert_held(hold, A1)
    await hold.reinstate()
    await hold.rig.reconcile()
    assert await hold.stored_in(A1) == await hold.collection_id("B")
    assert await hold.seen_by(A1) == ALL


async def test_reinstate_then_reconcile_repairs(hold: HoldRig) -> None:
    """What the source changed meanwhile stays hidden until it is read again (M12-96)."""
    await hold.retire()
    at_retire = await hold.contents(A_ITEMS, CATALOG)
    revision = hold.edit(A1)
    hold.add(NEW, "A", "g")
    await hold.rig.sync()
    await hold.reinstate()
    assert await hold.contents(A_ITEMS, CATALOG) == at_retire
    assert await hold.seen_by(A1) == []
    assert await hold.seen_by(A2_PUBLIC) == ALL  # no event: its evidence as at the retire
    rows = len(await hold.rig.evidence_rows(A1))
    await hold.rig.reconcile()
    assert "retired" not in await hold.counts()
    assert await hold.rig.current_revision(A1) == (revision, "fetched")
    assert len(await hold.rig.evidence_rows(A1)) == rows + 1
    assert await hold.stored_in(NEW) == await hold.collection_id("A")
    for item in (A1, NEW):
        assert await hold.seen_by(item) == ALL


# ---- criterion 9: a missing collection row ------------------------------------------------------


async def test_missing_row_holds(empty_database_url: str) -> None:
    upgrade(MIGRATIONS, empty_database_url)
    async with hold_rig(empty_database_url) as hold:
        collection = await hold.collection_id("A")
        for table, name in (
            ("assets", "assets_collection_fk"),
            ("coverage_items", "coverage_items_collection_fk"),
        ):
            await hold.rig.rows(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
        await hold.rig.rows("DELETE FROM collections WHERE id = %s", collection)
        before = await hold.contents(A_ITEMS, CATALOG)
        [evidence] = await evidence_counts(hold, A1)
        path = f"docs/{A1}.txt"
        for n in (1, 2):  # when it was retired is not known, so each event gets its row (M12-96)
            await hold.report(Change("changed", A1, f"orphan-{n}", path, revision_of(b"x")))
            assert hold.reads() == []
            assert await hold.contents(A_ITEMS, CATALOG) == before
            assert await evidence_counts(hold, A1) == [evidence + n]
            assert (await hold.counts())["retired"] == 1


# ---- criteria 10 and 11: no write of the state, nothing named in a log --------------------------


def test_no_write_of_retired_state() -> None:
    core = Path(__file__).resolve().parents[2] / "src" / "brain" / "core"
    for name in ("catalog/retired_reads.py", "coverage.py"):
        module = texts((core / name).read_bytes())
        assert rule_c(Path("core") / name, module) == []
        # Bare strings (docstrings) aside, a text that names the column is a query.
        found = [
            node.value
            for node in ast.walk(module.tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and COLUMN in node.value
        ]
        assert found, name
        assert all(value.startswith("SELECT ") for value in found), name


async def test_held_logs(hold: HoldRig, caplog: pytest.LogCaptureFixture) -> None:
    await hold.retire()
    hold.edit(A1)
    hold.add(NEW, "A", "public")
    hold.move(B2, "A")
    formatter = JsonFormatter()
    for run, most in ((hold.rig.sync, 0), (hold.rig.reconcile, 1)):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="brain"):
            await run()
        assert (await hold.counts())["retired"] >= 3
        lines = [formatter.format(record) for record in caplog.records]
        assert not [line for line in lines if "CANARY" in line or "Collection" in line]
        fields = [getattr(record, "fields", {}) for record in caplog.records]
        assert not [f for f in fields if {"A", "B"} & {str(value) for value in f.values()}]
        named = [f for line, f in zip(lines, fields, strict=True) if "retired" in line]
        assert len(named) == most
        assert all(set(f) == {"source_id", "count"} for f in named)
