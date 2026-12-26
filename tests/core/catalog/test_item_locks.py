"""The locks that the catalog's writers take on an item (``docs/work/M12-91.md`` criteria 1 to 3):
they let the foreign keys of an index job pass, and nothing else. Real PostgreSQL, synthetic data
only.

Mutations, each red: one of the five statements back to ``FOR UPDATE`` (criterion 1); one of them
without a lock, or with ``FOR KEY SHARE`` (criterion 2); ``lock_asset`` with ``FOR SHARE``; the
purge of a removed source with ``FOR NO KEY UPDATE`` (criterion 3).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog import assets, evidence, purge, revisions, snapshot
from brain.core.catalog.revisions import RevisionInput
from tests.core.catalog.conftest import AConn
from tests.core.catalog.helpers import past, sha
from tests.core.catalog.item_lock_support import (
    FIRST,
    NEWER,
    NOW,
    OLDER,
    SECOND,
    WRITES,
    Item,
    Turn,
    Write,
    an_item,
    begun,
    result,
    rows,
    save,
    state,
    waits,
)

pytestmark = pytest.mark.anyio

Connect = Callable[[], Awaitable[AConn]]


# --- criterion 1: a batch and an index job ------------------------------------------------------


@pytest.mark.parametrize("ended", ["batch", "job"])
@pytest.mark.parametrize("kind", WRITES)
async def test_a_batch_and_an_index_job_do_not_wait_for_each_other(
    aconn: AConn, source_id: UUID, connect: Connect, kind: str, ended: str
) -> None:
    """The batch has written item 2 and the job the entry of item 1; then each asks for the
    other's. With a stronger lock PostgreSQL would end the session that asks last: it alone looks
    for a deadlock soon."""
    one, two = await an_item(aconn, source_id), await an_item(aconn, source_id)
    batch, job = await connect(), await connect()
    for name, conn in (("batch", batch), ("job", job)):
        await conn.execute(f"SET deadlock_timeout = '{'10ms' if name == ended else '10min'}'")
        await conn.execute("BEGIN")
    await WRITES[kind](batch, two, FIRST)
    await save(job, one)

    async def write() -> object:
        return await WRITES[kind](batch, one, FIRST)

    asks = [(write(), job), (save(job, two), batch)]
    (first, held_by), (last, then_by) = asks if ended == "job" else reversed(asks)
    async with begun(first) as earlier, begun(last) as later:
        waited = [await waits(aconn, earlier, held_by), await waits(aconn, later, then_by)]
        await asyncio.gather(result(earlier), result(later))
        assert waited == [False, False]
    await batch.execute("COMMIT")
    await job.execute("COMMIT")
    saved = await rows(
        aconn, "SELECT asset_id FROM search_index_entries WHERE source_id = %s", source_id
    )
    assert {row[0] for row in saved} == {one.asset_id, two.asset_id}
    assert await state(aconn, one) == await state(aconn, two)


# --- criterion 2: two writers of one item --------------------------------------------------------


async def compare(
    aconn: AConn, source_id: UUID, connect: Connect, first: Write, second: Write
) -> tuple[Item, object, object]:
    """Both at the same time on one item, and one after the other on another: that the second waits
    for the first and that both ends are equal. The item and the results of the two writes.

    The first has the row, and only writes when the second waits: whoever read before the lock was
    granted would act on the item as it was."""
    item, other = await an_item(aconn, source_id), await an_item(aconn, source_id)
    holder, waiter = await connect(), await connect()
    await holder.execute("BEGIN")
    await holder.execute("SELECT 1 FROM assets WHERE id = %s FOR NO KEY UPDATE", (item.asset_id,))
    await waiter.execute("BEGIN")

    async def write() -> object:
        return await second(waiter, item, SECOND)

    async with begun(write()) as task:
        assert await waits(aconn, task, holder), "the second does not wait"
        one = await first(holder, item, FIRST)
        await holder.execute("COMMIT")
        two = await result(task)
        await waiter.execute("COMMIT")
    assert (one, two) == (await first(aconn, other, FIRST), await second(aconn, other, SECOND))
    assert await state(aconn, item) == await state(aconn, other)
    return item, one, two


@pytest.mark.parametrize("second", WRITES)
@pytest.mark.parametrize("first", WRITES)
async def test_the_second_writer_of_an_item_sees_what_the_first_committed(
    aconn: AConn, source_id: UUID, connect: Connect, first: str, second: str
) -> None:
    await compare(aconn, source_id, connect, WRITES[first], WRITES[second])


async def test_two_sessions_that_both_lock_an_item_wait_for_each_other(
    aconn: AConn, source_id: UUID, connect: Connect
) -> None:
    """Both by ``lock_asset`` alone. In the pairs above the first has the row by a statement of the
    test, so a lock that two sessions can hold at once would wait there too, and pass."""
    item = await an_item(aconn, source_id)
    holder, waiter = await connect(), await connect()
    for conn in (holder, waiter):
        await conn.execute("BEGIN")
    mine = await snapshot.lock_asset(holder, source_id, item.external_id)
    async with begun(snapshot.lock_asset(waiter, source_id, item.external_id)) as task:
        assert await waits(aconn, task, holder), "the second has the lock too"
        await holder.execute("COMMIT")
        assert await result(task) == mine
    await waiter.execute("COMMIT")


def known(*principals: str) -> Write:
    """A permission read as the engine records it."""

    async def write(conn: AConn, item: Item, turn: Turn) -> object:
        done = await evidence.record_known(conn, item.asset_id, principals, turn.read_at, NOW)
        return done.is_current

    return write


GRANT, REVOCATION = known("team:group/a", "team:group/b"), known("team:group/b")


def dated(write: Write, turn: Turn) -> Write:
    return lambda conn, item, _: write(conn, item, turn)


@pytest.mark.parametrize("newer", ["grant", "revocation"])
@pytest.mark.parametrize("newer_first", [True, False], ids=["newer first", "older first"])
async def test_a_grant_and_a_revocation_at_the_same_time(
    aconn: AConn, source_id: UUID, connect: Connect, newer: str, newer_first: bool
) -> None:
    """The newer read is current, whichever commits first. A narrower read that comes late hides
    the item (``record_known``)."""
    late, early = (GRANT, REVOCATION) if newer == "grant" else (REVOCATION, GRANT)
    writes = [dated(late, Turn("", NEWER)), dated(early, Turn("", OLDER))]
    first, second = writes if newer_first else reversed(writes)
    item, *_ = await compare(aconn, source_id, connect, first, second)
    ((*_, status, principals, _),) = (await state(aconn, item))["asset"]
    if newer == "revocation":
        assert (status, principals) == ("known", ["team:group/b"])
    elif newer_first:
        assert (status, principals) == ("unknown", [])
    else:
        assert (status, principals) == ("known", ["team:group/a", "team:group/b"])


async def test_two_records_of_one_revision(aconn: AConn, source_id: UUID, connect: Connect) -> None:
    """``revisions.record`` alone, without the item's lock that its callers hold: a fetched
    revision is not made ``denied`` by one who read it before it was fetched."""
    item = await an_item(aconn, source_id)
    denied = RevisionInput("r2", "denied", reason="denied")
    revision = await revisions.record(aconn, item.asset_id, denied)
    holder, waiter = await connect(), await connect()
    await holder.execute("BEGIN")
    await holder.execute(
        "SELECT 1 FROM asset_revisions WHERE id = %s FOR NO KEY UPDATE", (revision,)
    )
    async with begun(revisions.record(waiter, item.asset_id, denied)) as task:
        assert await waits(aconn, task, holder), "the second does not wait"
        fetched = RevisionInput("r2", content_hash=sha("r2"))
        assert await revisions.record(holder, item.asset_id, fetched) == revision
        await holder.execute("COMMIT")
        assert await result(task) == revision
    assert await rows(
        aconn,
        "SELECT crawl_status, reason, content_hash FROM asset_revisions WHERE id = %s",
        revision,
    ) == [("fetched", None, sha("r2"))]


# --- criterion 3: the purge -----------------------------------------------------------------------


async def held_by_a_purge(conn: AConn, item: Item, *, removed: bool) -> None:
    """Begin a batch of the purge: it holds the item and has not written yet."""
    source = purge.PurgeSource(item.source_id, "fake", not removed, removed)
    await conn.execute("BEGIN")
    await purge.hold(conn, source, [item.asset_id], past())


async def purged(conn: AConn, item: Item, *, removed: bool) -> None:
    kind: purge.Class = "removed" if removed else "deleted"
    await purge.purge_items(conn, [purge.Due(item.asset_id, kind, False)])
    await conn.execute("COMMIT")


async def test_an_entry_of_the_index_waits_for_the_purge_of_a_removed_source(
    aconn: AConn, source_id: UUID, connect: Connect
) -> None:
    item = await an_item(aconn, source_id)
    holder, job = await connect(), await connect()
    await held_by_a_purge(holder, item, removed=True)
    async with begun(save(job, item)) as task:
        assert await waits(aconn, task, holder), "the entry does not wait"
        await purged(holder, item, removed=True)
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            await result(task)
    for table in ("assets", "search_index_entries"):
        assert await rows(aconn, f"SELECT 1 FROM {table} WHERE source_id = %s", source_id) == []


@pytest.mark.parametrize("removed", [True, False], ids=["removed source", "tombstone"])
@pytest.mark.parametrize("kind", WRITES)
async def test_a_write_of_the_catalog_waits_for_the_purge(
    aconn: AConn, source_id: UUID, connect: Connect, kind: str, removed: bool
) -> None:
    """Whatever comes of it, the item is not back: its row is gone, or it stays a tombstone."""
    item = await an_item(aconn, source_id)
    await WRITES["deletion"](aconn, item, FIRST)
    holder, writer = await connect(), await connect()
    await held_by_a_purge(holder, item, removed=removed)

    async def write() -> object:
        return await WRITES[kind](writer, item, SECOND)

    async with begun(write()) as task:
        assert await waits(aconn, task, holder), "the write does not wait"
        await purged(holder, item, removed=removed)
        async with asyncio.timeout(60):
            await asyncio.wait({task})
    left = await assets.get(aconn, source_id, item.external_id)
    if removed:
        assert left is None
        return
    assert task.exception() is None
    assert left is not None
    assert left.deleted_at is not None
    assert (left.path, left.title, left.current_revision_id) == (item.external_id, None, None)
