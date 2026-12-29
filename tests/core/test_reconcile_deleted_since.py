"""A deletion that is newer than the snapshot of a reconcile wins (``docs/work/M12-81.md``
criterion 3).

The snapshot holds no deleted item, only the source's last change. So each case here
is one where the item that the reconcile found listed, fetched and read is changed by another
connection before it is written: it ends as the other one left it, and is counted
``skipped_concurrent``. Real PostgreSQL, the fake connector and store. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core.catalog import assets, checkpoints, purge, snapshot
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, DiscoveredItem, ItemRef
from brain.core.item_reads import Read, fetch_item
from brain.core.reconcile_write import Unit, Writer, write_unit
from brain.testing.fake_connector import make_source, revision_of
from tests.core.engine_support import Pause, Rig, make_rig, reconcile_between
from tests.core.text_support import Scripted

pytestmark = pytest.mark.anyio

DELETED = ["added", "deleted"]
CONTENT = b"synthetic"
TABLES = ("assets", "asset_changes", "asset_revisions", "permission_evidence", "coverage_items")
Between = Callable[[Rig], Awaitable[None]]


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    """The source lists ``x``, and the catalog does not hold it."""
    async with make_rig(engine_url, connector_cls=Scripted) as made:
        made.add("x", CONTENT, "g")
        yield made


async def report(rig: Rig, *kinds: str) -> None:
    """One sync whose batch has these changes of ``x``, ``added`` or ``deleted``. The source lists
    ``x`` all the time: a listing and the events of a source need not agree."""
    number = int(await rig.one("SELECT coalesce(max(seq), 0) FROM asset_changes"))
    revision = revision_of(CONTENT)
    changes = [
        Change("deleted", "x", f"event-{number}-{n}", "docs/x.txt")
        if kind == "deleted"
        else Change("added", "x", f"event-{number}-{n}", "docs/x.txt", revision)
        for n, kind in enumerate(kinds)
    ]
    connector = rig.connector
    assert isinstance(connector, Scripted)
    connector.script = lambda: ChangeBatch(changes, Checkpoint(str(number)), True)
    try:
        await rig.sync()
    finally:
        connector.script = None


async def kinds(rig: Rig) -> list[str]:
    return [kind for kind, _ in await rig.changes("x")]


async def rows(rig: Rig) -> dict[str, list[str]]:
    """Every row; an asset's current evidence shows in the table of the evidence."""
    found = {}
    for table in TABLES:
        texts = await rig.rows(f"SELECT (to_jsonb(t) - 'current_evidence_id')::text FROM {table} t")
        found[table] = sorted(row[0] for row in texts)
    return found


async def counts(rig: Rig) -> dict[str, Any]:
    """The counts of the one reconcile of the test."""
    [(status, found)] = [run[1:] for run in await rig.runs() if run[0] == "reconcile"]
    assert status == "succeeded"
    return found


async def purged(rig: Rig, item: str = "x") -> None:
    """The real purge of the deleted ``item``, a month later."""
    async with rig.pool.connection() as conn:
        now: datetime = await rig.one("SELECT now()")
        at = now + timedelta(days=30)
        [source] = await purge.list_sources(conn, at)
        async with conn.transaction():
            page = await purge.due_page(conn, source.id, at, None, 10)
            due = [each for each in page if each == (await rig.asset(item))[0]]
            await purge.hold(conn, source, due, now)
            found = await purge.still_due(conn, due, at)
            assert len(found) == 1
            await purge.purge_items(conn, found)


async def changed_between(rig: Rig, between: Between) -> None:
    """A reconcile that has fetched and read ``x`` when ``between`` runs; it must leave ``x`` as
    ``between`` left it."""
    left: list[dict[str, list[str]]] = []

    async def run() -> None:
        await between(rig)
        left.append(await rows(rig))

    await reconcile_between(rig, "permissions_read", run)
    now = await rows(rig)
    if not (await rig.asset("x"))[2]:  # live: the reconcile's read of it counts all the same
        for found in (left[0], now):
            del found["permission_evidence"]
    assert now == left[0]
    assert (await counts(rig))["skipped_concurrent"] == 1


CASES: dict[str, tuple[list[str], Between, list[str], bool]] = {
    "deleted, then restored and deleted again": (
        DELETED,
        lambda rig: report(rig, "added", "deleted"),
        [*DELETED, "restored", "deleted"],
        False,
    ),
    "not in the catalog, then created and deleted": (
        [],
        lambda rig: report(rig, "added", "deleted"),
        DELETED,
        False,
    ),
    "live, then deleted": (["added"], lambda rig: report(rig, "deleted"), DELETED, False),
    "deleted, then restored": (
        DELETED,
        lambda rig: report(rig, "added"),
        [*DELETED, "restored"],
        True,
    ),
    "deleted, then a deletion that is ignored": (
        DELETED,
        lambda rig: report(rig, "deleted"),
        [*DELETED, "ignored"],
        False,
    ),
    "deleted, then purged": (DELETED, purged, ["deleted"], False),
}


@pytest.mark.parametrize("name", CASES)
async def test_what_another_connection_did_since_the_snapshot_stays(rig: Rig, name: str) -> None:
    before, between, after, live = CASES[name]
    if before:
        await report(rig, *before)
    assert await kinds(rig) == before if before else await rig.rows("SELECT 1 FROM assets") == []
    await changed_between(rig, between)
    assert await kinds(rig) == after
    assert await rig.sees("x") is live


async def test_a_deleted_item_without_a_revision_that_is_purged_meanwhile_is_left(
    rig: Rig,
) -> None:
    """Neither ``deleted_at``, the revision nor the number of changes shows this purge."""
    await report(rig, "deleted")
    assert (await rig.asset("x"))[3] is None
    await changed_between(rig, purged)
    assert await kinds(rig) == ["deleted"]
    assert not await rig.sees("x")


async def test_a_deleted_item_without_any_change_row_counts_as_changed(rig: Rig) -> None:
    await report(rig, *DELETED)
    await rig.rows("DELETE FROM asset_changes")
    before = await rows(rig)
    await rig.reconcile()
    assert await rows(rig) == before
    assert await counts(rig) == {"skipped_concurrent": 1}
    assert not await rig.sees("x")


async def test_a_change_under_way_at_the_snapshot_is_newer_than_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sync has restored and deleted the item and not committed. A sync of another source logs
    its changes after that and commits before. The snapshot sees those of the other source only,
    with the higher numbers."""
    await report(rig, *DELETED)
    written, real = Pause(), checkpoints.save

    async def save(conn: Any, source_id: Any, *args: Any, **kwargs: Any) -> None:
        if source_id == rig.source_id:
            await written()
        await real(conn, source_id, *args, **kwargs)

    monkeypatch.setattr(checkpoints, "save", save)
    under_way = asyncio.create_task(report(rig, "added", "deleted"))
    await asyncio.wait_for(written.reached.wait(), 20)
    async with make_rig(rig.url) as other:
        other.add("theirs", b"other", "g")
        await other.sync()
        assert (await other.runs())[-1][1] == "succeeded"
    seen = await rig.rows(
        "SELECT a.external_id, c.kind FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "ORDER BY c.seq DESC LIMIT 2"
    )
    assert seen == [("theirs", "added"), ("x", "deleted")]

    async def commit() -> None:
        written.release()
        await under_way

    await reconcile_between(rig, "discover", commit)
    numbers = await rig.rows(
        "SELECT a.external_id FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "ORDER BY c.seq DESC LIMIT 1"
    )
    assert numbers == [("theirs",)]  # so the later commit has the lower numbers
    assert await kinds(rig) == [*DELETED, "restored", "deleted"]
    assert not await rig.sees("x")
    assert (await counts(rig))["skipped_concurrent"] == 1


@pytest.mark.parametrize("known", [False, True])
async def test_a_writer_without_the_number_leaves_every_deleted_item(rig: Rig, known: bool) -> None:
    """The same write with the number restores the item, so it is the number that decides."""
    await report(rig, *DELETED)
    await report(rig, "deleted")
    run_id = await rig.one("SELECT id FROM sync_runs ORDER BY started_at DESC LIMIT 1")
    writer = Writer(rig.env, rig.source_id, run_id, 1)
    assert writer.seen_to is None
    ref = ItemRef("x", "docs/x.txt", revision_of(CONTENT))
    source = make_source(rig.connector_type, source_id=rig.source_id)
    fetch = await fetch_item(rig.connector, source, ref, rig.env.store, writer.meter)
    now = rig.clock()
    read = Read("known", now, (rig.principal("g"),), now)
    unit = Unit("x", None, DiscoveredItem(ref, None, "available"), fetch, read, ingest=True)
    assert fetch.content is not None
    unit.confirmed = (fetch.content.source_revision, fetch.content.path)  # as the question gives
    async with rig.pool.connection() as conn:
        if known:
            writer.seen_to = await snapshot.seen_to(conn, rig.source_id)
        async with conn.transaction():
            await checkpoints.lock(conn, rig.source_id, now)
            await write_unit(writer, conn, unit)
    assert await rig.sees("x") is known
    if known:
        assert writer.counts.as_dict() == {"restored": 1, "fetched": 1}
    else:
        assert writer.counts.as_dict() == {"skipped_concurrent": 1}


# --- a database that goes back while a reconcile runs (docs/work/M12-66.md, amendment) -----------


async def spare(rig: Rig, *kinds: str) -> None:
    """Changes of ``y``, which the source does not list."""
    async with rig.pool.connection() as conn, conn.transaction():
        await checkpoints.lock(conn, rig.source_id, rig.clock())
        for kind in kinds:
            path = None if kind == "deleted" else "docs/y.txt"
            change = assets.Change(rig.source_id, "y", kind, str(uuid4()), path=path)
            assert (await assets.apply_change(conn, change)).applied


async def last(rig: Rig) -> tuple[int, UUID]:
    found: tuple[int, UUID] = await rig.one(
        "SELECT seq, id FROM asset_changes ORDER BY seq DESC LIMIT 1"
    )
    return found


async def gone_back(rig: Rig) -> None:
    """The database as a restore to before every change leaves it: the later rows are gone, and the
    sequence gives their numbers out again."""
    await rig.rows("DELETE FROM assets")
    assert await rig.one("SELECT count(*) FROM asset_changes") == 0
    await rig.rows("ALTER TABLE asset_changes ALTER COLUMN seq RESTART WITH 1")


@pytest.mark.parametrize("taken", [False, True], ids=["free", "with another change"])
async def test_an_item_deleted_after_the_database_went_back_stays_deleted(
    rig: Rig, taken: bool
) -> None:
    """The deletion has a number below that of the snapshot. That number is free, or another change
    has got it."""
    await report(rig, *DELETED)
    await spare(rig, *DELETED)
    number, row_id = await last(rig)

    async def back(rig: Rig) -> None:
        await gone_back(rig)
        await report(rig, *DELETED)
        assert (await last(rig))[0] < number
        if taken:
            await spare(rig, *DELETED)
            found = await last(rig)
            assert found[0] == number
            assert found[1] != row_id

    await changed_between(rig, back)
    assert await kinds(rig) == DELETED
    assert not await rig.sees("x")


async def test_a_purge_that_takes_the_last_change_of_the_snapshot_is_on_the_safe_side(
    rig: Rig,
) -> None:
    """The item was deleted before and is as it was, and it counts as changed. The next reconcile
    brings it back."""
    await report(rig, *DELETED)
    await spare(rig, *DELETED)
    await changed_between(rig, lambda rig: purged(rig, "y"))
    assert await kinds(rig) == DELETED
    await rig.reconcile()
    assert await kinds(rig) == [*DELETED, "restored"]
    assert await rig.sees("x")


async def test_an_item_whose_row_is_gone_meanwhile_is_a_new_one(rig: Rig) -> None:
    """The purge of a removed source takes the row. What a reconcile that is still under way does
    then is what it does with an item that the catalog never held: the next purge takes it."""
    await report(rig, *DELETED)
    before = (await rig.asset("x"))[0]

    async def gone() -> None:
        await rig.rows("DELETE FROM assets")

    await reconcile_between(rig, "permissions_read", gone)
    assert (await rig.asset("x"))[0] != before
    assert await kinds(rig) == ["added"]
    assert await counts(rig) == {"added": 1, "fetched": 1}
