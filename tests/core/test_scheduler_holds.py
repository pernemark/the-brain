"""Due times do not pile up while a job of their kind and source is there (``docs/work/M12-20.md``
criterion 11). Real PostgreSQL, an injected clock. Synthetic data only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import jobs, scheduler
from brain.core.job_types import Job
from tests.core.test_scheduler import NOW, WIDE, add

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
STEP = timedelta(minutes=5)
SYNC, RECONCILE = scheduler.SYNC, scheduler.RECONCILE


@pytest.fixture
async def conn(engine_url: str) -> AsyncIterator[AConn]:
    async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as connection:
        yield connection


async def live(conn: AConn, source_id: UUID) -> Counter[str]:
    """How many jobs of each kind the source has that are not finished."""
    cursor = await conn.execute(
        "SELECT kind FROM jobs WHERE payload->>'source_id' = %s "
        "AND state IN ('queued', 'running', 'failed')",
        (str(source_id),),
    )
    return Counter(row[0] for row in await cursor.fetchall())


async def lease(conn: AConn, kind: str, at: datetime) -> Job:
    job = await jobs.lease(conn, "w", [kind], 86_400, clock=lambda: at)
    assert job is not None
    return job


async def limited(conn: AConn, job: Job, at: datetime, error: str = "RateLimited") -> Job:
    return await jobs.fail(conn, job, error, retry_after=86_400, clock=lambda: at)


@pytest.mark.parametrize("state", ["waiting", "queued", "running then limited"])
async def test_twelve_due_times_add_no_sync_while_one_is_there(conn: AConn, state: str) -> None:
    """Mutations: drop the hold; look at waiting jobs only; hold both kinds at once."""
    slow = await add(conn, "slow", reconcile=None)
    first = await scheduler.tick(conn, NOW, WIDE)
    held = first[0].job_id
    job = None if state == "queued" else await lease(conn, SYNC, NOW)
    if state == "waiting":
        assert job is not None
        await limited(conn, job, NOW)
    other = await add(conn, "other", reconcile="*/5 * * * *")
    await conn.execute(
        "UPDATE sources SET reconcile_schedule = '*/5 * * * *' WHERE id = %s", (slow,)
    )
    for number in range(1, 13):
        at = NOW + number * STEP
        ticked = await scheduler.tick(conn, at, WIDE)
        due = at.replace(second=0)
        assert {(s.source_id, s.kind, s.due) for s in ticked} == {
            (source, kind, due) for source in (slow, other) for kind in (SYNC, RECONCILE)
        }
        assert [s.job_id for s in ticked if (s.source_id, s.kind) == (slow, SYNC)] == [held]
        # every other job is done at once, so its next due time is not held
        await conn.execute(
            "UPDATE jobs SET state = 'succeeded' WHERE state = 'queued' AND id <> %s", (held,)
        )
    if state == "running then limited":
        assert job is not None
        await limited(conn, job, NOW + 12 * STEP)
        await scheduler.tick(conn, NOW + 12 * STEP, WIDE)
    assert await live(conn, slow) == {SYNC: 1}
    cursor = await conn.execute(
        "SELECT payload->>'source_id', kind, count(*) FROM jobs GROUP BY 1, 2"
    )
    assert {(row[0], row[1]): row[2] for row in await cursor.fetchall()} == {
        (str(slow), SYNC): 1,
        (str(slow), RECONCILE): 12,
        (str(other), SYNC): 12,
        (str(other), RECONCILE): 12,
    }


@pytest.mark.parametrize("end", ["succeeded", "dead"])
async def test_the_tick_after_the_job_ended_adds_the_latest_due_time_once(
    conn: AConn,
    end: str,
) -> None:
    source_id = await add(conn, "ended", reconcile=None)
    await scheduler.tick(conn, NOW, WIDE)
    if end == "dead":
        await conn.execute("UPDATE jobs SET max_attempts = 1")
    job = await lease(conn, SYNC, NOW)
    at = NOW + 12 * STEP
    await scheduler.tick(conn, at, WIDE)
    if end == "dead":
        assert (await limited(conn, job, at)).state == "dead"
    else:
        await jobs.complete(conn, job, clock=lambda: at)
    assert await live(conn, source_id) == {}
    for _ in range(2):
        [added] = await scheduler.tick(conn, at, WIDE)
        assert added.due == at.replace(second=0)
        found = await jobs.get(conn, added.job_id)
        assert found is not None
        assert found.idempotency_key == scheduler.job_key(SYNC, source_id, added.due)
    assert await live(conn, source_id) == {SYNC: 1}


async def test_a_sync_that_failed_with_another_error_holds_nothing(conn: AConn) -> None:
    source_id = await add(conn, "failing", reconcile=None)
    await scheduler.tick(conn, NOW, WIDE)
    await limited(conn, await lease(conn, SYNC, NOW), NOW, "ConnectorError")
    await scheduler.tick(conn, NOW + STEP, WIDE)
    assert await live(conn, source_id) == {SYNC: 2}


async def test_of_several_holders_the_oldest_due_is_returned_and_a_future_job_holds_nothing(
    conn: AConn,
) -> None:
    source_id = await add(conn, "several", reconcile=None)
    payload = {"source_id": str(source_id)}
    await jobs.enqueue(conn, SYNC, payload, "future", NOW + STEP, clock=lambda: NOW)
    [added] = await scheduler.tick(conn, NOW, WIDE)
    assert await live(conn, source_id) == {SYNC: 2}  # the future job did not hold it
    [again] = await scheduler.tick(conn, NOW + STEP, WIDE)
    assert again.job_id == added.job_id
