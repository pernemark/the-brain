"""``catalog.checkpoints`` and ``catalog.runs`` (M02-5 criterion 2, M02-11 2)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.catalog import checkpoints, runs, sources
from tests.core.catalog.conftest import AConn

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 1, 1, tzinfo=UTC)


async def raw(aconn: AConn, source_id: UUID) -> tuple[Any, ...] | None:
    cursor = await aconn.execute(
        "SELECT checkpoint, updated_at FROM sync_checkpoints WHERE source_id = %s", (source_id,)
    )
    row = await cursor.fetchone()
    return None if row is None else tuple(row)


async def test_locking_a_source_with_no_row_inserts_a_null_checkpoint(
    aconn: AConn, source_id: UUID
) -> None:
    """Mutation: insert an empty checkpoint value in place of NULL (the next sync would be
    incremental, with an empty checkpoint, instead of a backfill)."""
    async with aconn.transaction():
        assert await checkpoints.lock(aconn, source_id, NOW) is None
    assert await raw(aconn, source_id) == (None, NOW)


async def test_a_saved_checkpoint_is_read_back_by_the_next_lock(
    aconn: AConn, source_id: UUID
) -> None:
    async with aconn.transaction():
        assert await checkpoints.lock(aconn, source_id, NOW) is None
        await checkpoints.save(aconn, source_id, "37", NOW + timedelta(minutes=1))
    async with aconn.transaction():
        assert await checkpoints.lock(aconn, source_id, NOW + timedelta(minutes=2)) == "37"
    row = await raw(aconn, source_id)
    assert row is not None
    assert row[0] == "37"  # a JSON string
    assert row[1] == NOW + timedelta(minutes=1)  # a lock alone does not touch updated_at


async def test_a_rolled_back_save_leaves_the_checkpoint_unchanged(
    aconn: AConn, source_id: UUID
) -> None:
    async with aconn.transaction():
        await checkpoints.lock(aconn, source_id, NOW)
        await checkpoints.save(aconn, source_id, "1", NOW)

    async def failing_batch() -> None:
        async with aconn.transaction():
            await checkpoints.lock(aconn, source_id, NOW)
            await checkpoints.save(aconn, source_id, "2", NOW)
            raise RuntimeError("the batch fails")

    with pytest.raises(RuntimeError):
        await failing_batch()
    async with aconn.transaction():
        assert await checkpoints.lock(aconn, source_id, NOW) == "1"


async def blocked_backends(aconn: AConn) -> int:
    cursor = await aconn.execute(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock'"
    )
    row = await cursor.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("row_exists", [False, True])
async def test_a_second_lock_waits_for_the_first_transaction_and_reads_what_it_committed(
    aconn: AConn,
    source_id: UUID,
    connect: Callable[[], Awaitable[AConn]],
    row_exists: bool,
) -> None:
    """Mutation: drop FOR UPDATE. With no row the INSERT of the second waits by itself, so the
    case with a committed row is the one that needs the lock."""
    if row_exists:
        async with aconn.transaction():
            await checkpoints.lock(aconn, source_id, NOW)
            await checkpoints.save(aconn, source_id, "start", NOW)
    first, second = await connect(), await connect()
    async with first.transaction():
        assert await checkpoints.lock(first, source_id, NOW) == ("start" if row_exists else None)
        waiting = asyncio.create_task(_locked_read(second, source_id))
        for _ in range(500):  # until the second transaction waits on the row lock
            if await blocked_backends(aconn):
                break
            await asyncio.sleep(0.01)
        assert await blocked_backends(aconn) == 1
        assert not waiting.done()
        await checkpoints.save(first, source_id, "A", NOW)
    assert await asyncio.wait_for(waiting, 10) == "A"


async def _locked_read(conn: AConn, source_id: UUID) -> str | None:
    async with conn.transaction():
        return await checkpoints.lock(conn, source_id, NOW)


async def test_a_run_is_started_and_finished_with_its_counts(aconn: AConn, source_id: UUID) -> None:
    run_id = await runs.start(aconn, source_id, "backfill", NOW, job_key="sync:x:1", job_attempt=1)
    cursor = await aconn.execute(
        "SELECT kind, job_key, started_at, finished_at, status, counts FROM sync_runs "
        "WHERE id = %s",
        (run_id,),
    )
    assert await cursor.fetchone() == ("backfill", "sync:x:1", NOW, None, "running", {})
    await runs.set_counts(aconn, run_id, {"added": 3}, job_attempt=1)
    await runs.finish(
        aconn, run_id, "failed", {"added": 3, "error_class": "OperationalError"}, NOW, job_attempt=1
    )
    cursor = await aconn.execute(
        "SELECT finished_at, status, counts FROM sync_runs WHERE id = %s", (run_id,)
    )
    assert await cursor.fetchone() == (
        NOW,
        "failed",
        {"added": 3, "error_class": "OperationalError"},
    )


async def test_a_reconcile_run_is_reused_by_its_job_key_and_a_sync_run_is_not(
    aconn: AConn, source_id: UUID
) -> None:
    first = await runs.start(
        aconn, source_id, "reconcile", NOW, job_key="reconcile:x:1", job_attempt=1
    )
    await runs.finish(aconn, first, "failed", {"error_class": "X"}, NOW, job_attempt=1)
    retry = await runs.start(
        aconn,
        source_id,
        "reconcile",
        NOW + timedelta(minutes=5),
        job_key="reconcile:x:1",
        job_attempt=2,
    )
    assert retry == first
    cursor = await aconn.execute(
        "SELECT status, finished_at, counts, started_at FROM sync_runs WHERE id = %s", (first,)
    )
    assert await cursor.fetchone() == ("running", None, {}, NOW + timedelta(minutes=5))
    other = await runs.start(
        aconn, source_id, "reconcile", NOW, job_key="reconcile:x:2", job_attempt=1
    )
    assert other != first
    a = await runs.start(aconn, source_id, "incremental", NOW, job_key="sync:x:1", job_attempt=1)
    b = await runs.start(aconn, source_id, "incremental", NOW, job_key="sync:x:1", job_attempt=1)
    assert a != b  # one row per attempt of a sync


async def test_a_run_of_an_unknown_source_is_refused(aconn: AConn) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        await runs.start(aconn, UUID(int=1), "backfill", NOW, job_key="k", job_attempt=1)


async def test_list_scheduled_holds_only_enabled_sources(aconn: AConn) -> None:
    on = await sources.upsert(aconn, name="en-on-" + str(NOW.timestamp()), connector_type="fake")
    off = await sources.upsert(
        aconn, name="en-off-" + str(NOW.timestamp()), connector_type="fake", enabled=False
    )
    ids = {s.id for s in await sources.list_scheduled(aconn)}
    assert on.id in ids
    assert off.id not in ids


async def test_a_collection_without_a_name_keeps_a_stored_name(
    aconn: AConn, source_id: UUID
) -> None:
    created = await sources.upsert_collection(aconn, source_id, "c1")
    assert created.name == "c1"  # named by its external id
    named = await sources.upsert_collection(aconn, source_id, "c1", "Docs")
    assert named.id == created.id
    assert named.name == "Docs"
    again = await sources.upsert_collection(aconn, source_id, "c1")
    assert again.id == created.id
    assert again.name == "Docs"  # a sync's change carries no name and must not erase it
