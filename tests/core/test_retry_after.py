"""When a job that met a rate limit runs again (``docs/work/M12-20.md`` criterion 10).

The real queue and worker on real PostgreSQL, with an injected clock. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.core import jobs, retry_policy, worker
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.job_types import Job
from tests.core.jobs_support import T0, FakeClock

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
Pool = AsyncConnectionPool[AConn]


class OwnLimit(RateLimited):
    """Not exactly the core's class."""


class Lookalike(ConnectorError):
    retry_after = 3600


async def failed(pool: Pool, conn: AConn, error: Exception, *, number: int = 1, **kw: Any) -> Any:
    """``number`` jobs that the worker ran once at ``T0`` and that raised ``error``."""
    ids = [
        await jobs.enqueue(conn, "k", {}, str(uuid4()), clock=FakeClock(), **kw)
        for _ in range(number)
    ]
    stop, ran = asyncio.Event(), 0

    async def handler(job: Job) -> None:
        nonlocal ran
        ran += 1
        if ran == number:
            stop.set()
        raise error

    await asyncio.wait_for(
        worker.run(pool.connection, {"k": handler}, stop, clock=FakeClock()), timeout=20
    )
    found = [await jobs.get(conn, job_id) for job_id in ids]
    return found if number > 1 else found[0]


async def leased_at(conn: AConn, seconds: float) -> UUID | None:
    clock = FakeClock(T0 + timedelta(seconds=seconds))
    job = await jobs.lease(conn, "w", None, 60, clock=clock)
    return None if job is None else job.id


async def test_the_job_runs_again_after_the_source_s_wait_and_within_a_minute(
    pool: Pool, jconn: AConn
) -> None:
    """Mutations: ignore ``retry_after``; take the spread off."""
    job = await failed(pool, jconn, RateLimited(3600))
    assert (job.state, job.last_error, job.attempts) == ("failed", "RateLimited", 1)
    assert await leased_at(jconn, 3599) is None
    assert await leased_at(jconn, 3660) == job.id


async def test_a_wait_of_zero_never_shortens_the_backoff(pool: Pool, jconn: AConn) -> None:
    job = await failed(pool, jconn, RateLimited(0))
    backoff = retry_policy.delay_seconds(1, job.id)
    assert await leased_at(jconn, backoff - 0.01) is None
    assert await leased_at(jconn, 60) == job.id


@pytest.mark.parametrize(
    "error", [RateLimited(), OwnLimit(3600), Lookalike(), ValueError("x")], ids=lambda e: type(e)
)
async def test_without_a_wait_or_with_any_other_error_the_backoff_alone_applies(
    pool: Pool, jconn: AConn, error: Exception
) -> None:
    job = await failed(pool, jconn, error)
    assert job.run_after == retry_policy.next_run_after(1, T0, job.id)


async def test_the_last_attempt_is_dead(pool: Pool, jconn: AConn) -> None:
    job = await failed(pool, jconn, RateLimited(3600), max_attempts=1)
    assert (job.state, job.last_error) == ("dead", "RateLimited")
    assert await leased_at(jconn, 10 * 86_400) is None


async def test_jobs_that_met_one_limit_do_not_return_together(pool: Pool, jconn: AConn) -> None:
    one, two = await failed(pool, jconn, RateLimited(3600), number=2)
    assert one.run_after != two.run_after
    for job in (one, two):
        assert timedelta(seconds=3600) <= job.run_after - T0 < timedelta(seconds=3660)


@pytest.mark.parametrize("attempts", [1, 2, 5, 100])
@pytest.mark.parametrize("wait", [0, 1, 45, 3600, 86_400])
def test_the_retry_is_the_later_of_the_backoff_and_the_spread_wait(
    attempts: int, wait: int
) -> None:
    for number in range(50):
        job_id = UUID(int=number)
        backoff = retry_policy.next_run_after(attempts, T0, job_id)
        due = retry_policy.next_run_after(attempts, T0, job_id, wait)
        assert due >= max(backoff, T0 + timedelta(seconds=wait))
        assert due == backoff or due <= T0 + timedelta(seconds=wait + 60)
        assert due == retry_policy.next_run_after(attempts, T0, job_id, wait)


@pytest.mark.parametrize("wait", [-1, True, 1.5, "60"])
def test_the_policy_refuses_a_wait_that_is_not_whole_seconds(wait: Any) -> None:
    with pytest.raises(ValueError, match="retry_after"):
        retry_policy.next_run_after(1, T0, UUID(int=1), wait)
