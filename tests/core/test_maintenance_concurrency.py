"""Concurrent and repeated maintenance (M12-9 criterion 10). Real PostgreSQL, four connections.
Synthetic data only.

Four runs at once delete each job and sweep each run once. Dropping ``SKIP LOCKED`` from the
purge pick does not turn that test red (a blocked ``FOR UPDATE`` skips the deleted rows and
``LIMIT`` reads on); ``tests/core/test_job_retention.py::
test_rows_locked_by_another_transaction_are_skipped_not_waited_for`` catches it
(``docs/work/M12-17.md`` decision 7)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from brain.config import Settings
from brain.core import job_retention, jobs, maintenance, pipeline_trigger
from brain.core.maintenance import MaintenanceResult
from tests.core.maintenance_support import DAY, NOW, Db
from tests.core.test_job_retention import many

pytestmark = pytest.mark.anyio
STALE = 50
ELIGIBLE = 3000


def connector(url: str) -> Any:
    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(url) as conn:
            yield conn

    return connect


async def stale_runs(db: Db, count: int) -> None:
    for number in range(count):
        await db.run(key=f"sync:gone-{number}", attempt=1, started_at=NOW - timedelta(hours=3))


async def test_four_runs_at_once_delete_each_job_and_sweep_each_run_once(
    mdb: Db, caplog: pytest.LogCaptureFixture
) -> None:
    await many(mdb, ELIGIBLE)
    await stale_runs(mdb, STALE)
    caplog.set_level(logging.INFO)
    connect = connector(mdb.url)
    results = await asyncio.wait_for(
        asyncio.gather(*[maintenance.run_once(connect, Settings(), lambda: NOW) for _ in range(4)]),
        120,
    )
    assert sum(r.purged for r in results) == ELIGIBLE
    assert sum(r.swept for r in results) == STALE
    assert await mdb.one("SELECT count(*) FROM jobs") == 0
    assert await mdb.one("SELECT count(*) FROM sync_runs WHERE status = 'failed'") == STALE
    assert len([r for r in caplog.records if r.getMessage() == "run abandoned"]) == STALE


async def test_running_it_twice_changes_nothing_the_second_time(mdb: Db) -> None:
    await many(mdb, 40)
    await stale_runs(mdb, 3)
    await mdb.job("kept", "queued", updated_at=NOW - 90 * DAY)
    connect = connector(mdb.url)
    assert await maintenance.run_once(connect, Settings(), lambda: NOW) == MaintenanceResult(3, 40)
    runs = await mdb.rows("SELECT * FROM sync_runs ORDER BY id")
    rows = await mdb.rows("SELECT * FROM jobs ORDER BY id")
    assert await maintenance.run_once(connect, Settings(), lambda: NOW) == MaintenanceResult(0, 0)
    assert await mdb.rows("SELECT * FROM sync_runs ORDER BY id") == runs
    assert await mdb.rows("SELECT * FROM jobs ORDER BY id") == rows


async def test_a_purge_beside_a_worker_the_scheduler_and_the_followers_touches_no_live_job(
    mdb: Db,
) -> None:
    await many(mdb, ELIGIBLE)
    live = [await mdb.job(f"live-{n}", "queued", kind="live", updated_at=NOW) for n in range(30)]
    run = await mdb.run("succeeded", key="reconcile:a", attempt=1)
    await mdb.job("reconcile:a", "running", kind="reconcile", updated_at=NOW - 60 * DAY)
    done = asyncio.Event()
    seen: dict[str, Any] = {}

    async def purging() -> None:
        async with await psycopg.AsyncConnection.connect(mdb.url) as conn:
            seen["purged"] = await job_retention.purge(conn, NOW, Settings())
        done.set()

    async def working() -> None:
        async with await psycopg.AsyncConnection.connect(mdb.url, autocommit=True) as conn:
            while len(seen.setdefault("finished", [])) < len(live):
                job = await jobs.lease(conn, "w", ["live"], 60, clock=lambda: NOW)
                if job is None:
                    await asyncio.sleep(0.005)
                    continue
                await jobs.heartbeat(conn, job, 60, clock=lambda: NOW)
                await jobs.complete(conn, job, clock=lambda: NOW)
                seen["finished"].append(job.id)

    async def enqueueing() -> None:
        async with await psycopg.AsyncConnection.connect(mdb.url, autocommit=True) as conn:
            ids = {}
            for number in range(1, 400, 7):  # keys of rows the purge is deleting
                ids[number] = await jobs.enqueue(
                    conn, "other", {}, f"bulk-{number}", clock=lambda: NOW
                )
            await pipeline_trigger.enqueue_after_run(
                conn, ("a", "b"), mdb.source_id, run, clock=lambda: NOW
            )
            seen["enqueued"] = ids

    await asyncio.wait_for(asyncio.gather(purging(), working(), enqueueing()), 120)
    assert seen["purged"] >= 1
    assert sorted(seen["finished"]) == sorted(live)
    states = await mdb.rows("SELECT state, attempts FROM jobs WHERE kind = 'live'")
    assert states == [("succeeded", 1)] * len(live)  # each live job ran once, none was deleted
    assert (
        await mdb.one("SELECT state FROM jobs WHERE idempotency_key = 'reconcile:a'") == "running"
    )
    for number, job_id in seen["enqueued"].items():
        found = await mdb.rows(
            "SELECT id, state FROM jobs WHERE idempotency_key = %s", f"bulk-{number}"
        )
        # the old row (purge rolled back or not yet there), or a new one inserted after the delete
        assert len(found) <= 1
        if found:
            assert found[0][0] == job_id or found[0][1] == "queued"
    assert await mdb.one("SELECT count(*) FROM jobs WHERE kind IN ('a', 'b')") == 2
