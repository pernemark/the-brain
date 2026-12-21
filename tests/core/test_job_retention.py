"""Retention of finished jobs, the window and the scheduler's keys (M12-9 criteria 6 and 7). Real
PostgreSQL, an injected clock. Synthetic data only.

Mutations (each turns the named tests red): ``<`` for ``<=`` (the boundary), ``failed`` among the
finished states (the old ``failed`` row), one window for both states (the 8-day ``dead`` row), drop
``SKIP LOCKED`` (the lock test waits and times out), drop the newest-job rule (the tick after the
purge adds a duplicate ``t3`` job)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain.config import Settings
from brain.core import job_retention, scheduler
from brain.core.catalog import sources
from brain.core.maintenance_policy import PURGE_BATCH
from brain.permissions.permission_policy import Freshness
from tests.core.maintenance_support import DAY, DEAD_WINDOW, NOW, SUCCEEDED_WINDOW, Db

pytestmark = pytest.mark.anyio
SETTINGS = Settings()
STATES = ("queued", "running", "failed", "succeeded", "dead")
WINDOW = {"succeeded": SUCCEEDED_WINDOW, "dead": DEAD_WINDOW}
SEC = timedelta(seconds=1)


async def purge(db: Db, **kw: Any) -> int:
    return await job_retention.purge(db.conn, NOW, SETTINGS, **kw)


@pytest.mark.parametrize("state", STATES)
async def test_only_finished_jobs_at_their_window_are_deleted(mdb: Db, state: str) -> None:
    """Mutations: ``<`` for ``<=``; ``failed`` among the finished states."""
    window = WINDOW.get(state, SUCCEEDED_WINDOW)
    await mdb.job("edge", state, updated_at=NOW - window, lease_until=NOW + DAY, attempts=1)
    await mdb.job("inside", state, updated_at=NOW - window + SEC, lease_until=NOW + DAY, attempts=1)
    await mdb.job("ancient", state, updated_at=NOW - 400 * DAY, lease_until=NOW + DAY, attempts=1)
    deleted = await purge(mdb)
    if state in WINDOW:
        assert await mdb.keys() == {"inside"}
        assert deleted == 2
    else:
        assert await mdb.keys() == {"edge", "inside", "ancient"}
        assert deleted == 0


async def test_the_two_windows_are_independent(mdb: Db) -> None:
    """Mutation: one window for both states (the 8-day ``dead`` row is deleted)."""
    old = NOW - timedelta(days=8)
    await mdb.job("done", "succeeded", updated_at=old)
    await mdb.job("diagnostic", "dead", updated_at=old)
    assert await purge(mdb) == 1
    assert await mdb.keys() == {"diagnostic"}


async def test_a_second_call_deletes_nothing_and_logs_the_count_only(
    mdb: Db, caplog: pytest.LogCaptureFixture
) -> None:
    await mdb.job("a", "succeeded", updated_at=NOW - 30 * DAY, payload={"x": "CANARY"})
    caplog.set_level(logging.DEBUG)
    assert await purge(mdb) == 1
    assert await purge(mdb) == 0
    records = [r for r in caplog.records if r.getMessage() == "jobs purged"]
    assert [r.fields for r in records] == [{"count": 1}, {"count": 0}]  # type: ignore[attr-defined]
    assert all(r.levelno == logging.INFO for r in records)


class Counting:
    """The batch connection with a count of the delete statements, and a hook after each."""

    def __init__(self, conn: Any, after: Any = None) -> None:
        self.conn, self.after, self.statements = conn, after, 0

    def transaction(self) -> Any:
        return self.conn.transaction()

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        cursor = await self.conn.execute(*args, **kwargs)
        self.statements += 1
        if self.after is not None:
            self.after()
        return cursor


async def many(db: Db, count: int) -> None:
    await db.conn.execute(
        "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, run_after, "
        "created_at, updated_at) SELECT 'other', '{}'::jsonb, 'bulk-' || g, 'succeeded', 1, "
        "%s, %s, %s FROM generate_series(1, %s) AS g",
        (NOW - 30 * DAY, NOW - 30 * DAY, NOW - 30 * DAY, count),
    )


async def test_eligible_rows_go_in_batches_of_a_thousand(mdb: Db) -> None:
    await many(mdb, 2500)
    counting = Counting(mdb.conn)
    assert await job_retention.purge(counting, NOW, SETTINGS) == 2500  # type: ignore[arg-type]
    assert counting.statements == 3
    assert PURGE_BATCH == 1000
    assert await mdb.keys() == set()


async def test_a_stop_event_set_after_the_first_batch_stops_after_a_thousand(mdb: Db) -> None:
    await many(mdb, 2500)
    stop = asyncio.Event()
    counting = Counting(mdb.conn, stop.set)
    assert await job_retention.purge(counting, NOW, SETTINGS, stop_event=stop) == 1000  # type: ignore[arg-type]
    assert len(await mdb.keys()) == 1500


async def test_rows_locked_by_another_transaction_are_skipped_not_waited_for(mdb: Db) -> None:
    """Mutation: drop ``SKIP LOCKED`` (the purge waits for the lock and the timeout fails it)."""
    for number in range(30):
        await mdb.job(f"old-{number:02}", "succeeded", updated_at=NOW - 30 * DAY)
    async with await psycopg.AsyncConnection.connect(mdb.url) as other:
        await other.execute(
            "SELECT id FROM jobs WHERE idempotency_key < 'old-10' FOR UPDATE"
        )  # 10 rows
        assert await asyncio.wait_for(purge(mdb), 10) == 20
        assert len(await mdb.keys()) == 10
        await other.rollback()
    assert await purge(mdb) == 10
    assert await mdb.keys() == set()


# ---- criterion 7: the scheduler's keys -------------------------------------------------------


def due_times() -> tuple[Any, Any, Any]:
    base = NOW - 100 * DAY
    return base, base + timedelta(minutes=5), base + timedelta(minutes=10)


async def scheduled(db: Db, kind: str, due: Any, source: Any = None) -> str:
    key = scheduler.job_key(kind, source or db.source_id, due)
    await db.job(key, "succeeded", kind=kind, run_after=due, updated_at=due, source_id=source)
    return key


async def test_the_newest_scheduler_job_is_kept_at_any_age_and_older_ones_go(mdb: Db) -> None:
    """Mutation: drop the newest-job rule."""
    t1, t2, t3 = due_times()
    [await scheduled(mdb, scheduler.SYNC, t) for t in (t1, t2)]
    k3 = await scheduled(mdb, scheduler.SYNC, t3)
    assert await purge(mdb) == 2
    assert await mdb.keys() == {k3}
    assert await purge(mdb) == 0


async def test_another_source_or_the_other_kind_does_not_count_as_newer(mdb: Db) -> None:
    t1, _, t3 = due_times()
    k1 = await scheduled(mdb, scheduler.SYNC, t1)
    await scheduled(mdb, scheduler.SYNC, t3, uuid4())  # another source, newer
    await scheduled(mdb, scheduler.RECONCILE, t3)  # the other kind, newer
    assert await purge(mdb) == 0  # each is the newest of its own kind and source
    assert k1 in await mdb.keys()
    assert len(await mdb.keys()) == 3


async def test_a_tick_after_the_purge_adds_no_duplicate_and_the_next_due_time_frees_the_old_one(
    mdb: Db,
) -> None:
    created = await sources.upsert(
        mdb.conn, name="ticked", connector_type="fake", schedule="*/5 * * * *"
    )
    base = NOW - 100 * DAY
    t1, t2, t3 = base, base + timedelta(minutes=5), base + timedelta(minutes=10)
    for due in (t1, t2, t3):
        await scheduled(mdb, scheduler.SYNC, due, created.id)
    before = await mdb.one(
        "SELECT id FROM jobs WHERE idempotency_key = %s",
        scheduler.job_key(scheduler.SYNC, created.id, t3),
    )
    assert await purge(mdb) == 2
    wide = Freshness(366 * 86_400)
    [again] = [
        s for s in await scheduler.tick(mdb.conn, t3 + 10 * SEC, wide) if s.source_id == created.id
    ]
    assert (again.due, again.job_id) == (t3, before)
    assert await mdb.one("SELECT count(*) FROM jobs") == 1
    t4 = t3 + timedelta(minutes=5)
    await scheduler.tick(mdb.conn, t4 + SEC, wide)
    assert await mdb.one("SELECT count(*) FROM jobs") == 2
    assert await purge(mdb) == 1  # t3 may go now
    assert await mdb.keys() == {scheduler.job_key(scheduler.SYNC, created.id, t4)}


async def test_a_source_disabled_after_its_newest_job_keeps_that_job(mdb: Db) -> None:
    t1, _, t3 = due_times()
    await scheduled(mdb, scheduler.RECONCILE, t1)
    k3 = await scheduled(mdb, scheduler.RECONCILE, t3)
    await mdb.conn.execute("UPDATE sources SET enabled = false WHERE id = %s", (mdb.source_id,))
    assert await purge(mdb) == 1
    assert await mdb.keys() == {k3}
