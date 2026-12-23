"""The sweep beside live workers (M12-9 criterion 5): ``engine.run_worker`` with a fake connector
that waits in ``changes`` (or ``discover``), a heartbeat the test ticks and a queue clock the test
moves. No sleep stands in for time. Synthetic data only.

Mutation: sweep by age (``started_at <= now - grace``) instead of by lease: the first test turns
red."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.job_types import Job
from brain.core.run_sweep import sweep
from tests.core.engine_support import Pause, Rig
from tests.core.jobs_support import Ticker

pytestmark = pytest.mark.anyio
WAIT = 30.0
LEASE = 60.0
GRACE = timedelta(seconds=300)


class Offset:
    """The queue's clock: real time plus an offset the test moves (leases and retries only)."""

    def __init__(self) -> None:
        self.shift = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.shift


class Gates:
    """A hook whose n-th call waits at the n-th gate; calls past the last gate pass."""

    def __init__(self, count: int = 1) -> None:
        self.gates = [Pause() for _ in range(count)]
        self.calls = 0

    async def __call__(self, *args: Any) -> None:
        index, self.calls = self.calls, self.calls + 1
        if index < len(self.gates):
            await self.gates[index](*args)


@asynccontextmanager
async def worker(rig: Rig, clock: Callable[[], datetime], ticker: Ticker) -> AsyncIterator[Any]:
    stop = asyncio.Event()
    task = asyncio.create_task(
        engine.run_worker(
            rig.env, stop, clock=clock, sleep=ticker, lease_seconds=LEASE, poll_seconds=0.01
        )
    )
    try:
        yield task
    finally:
        stop.set()
        if not task.done():
            await asyncio.wait_for(task, WAIT)


async def enqueue(rig: Rig, kind: str, key: str, clock: Callable[[], datetime]) -> UUID:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(conn, kind, {"source_id": str(rig.source_id)}, key, clock=clock)


async def job_of(rig: Rig, job_id: UUID) -> Job:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def sweep_at(rig: Rig, now: datetime) -> int:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return len(await sweep(conn, now, GRACE))


async def until(check: Callable[[], Any]) -> None:
    async with asyncio.timeout(WAIT):
        while not await check():
            await asyncio.sleep(0.02)


async def run_states(rig: Rig) -> list[tuple[str, str, int | None, dict[str, Any]]]:
    return [
        (r[0], r[1], r[2], r[3])
        for r in await rig.rows(
            "SELECT kind, status, job_attempt, counts FROM sync_runs ORDER BY started_at, id"
        )
    ]


async def job_in(rig: Rig, job_id: UUID, state: str) -> None:
    async def check() -> bool:
        return (await job_of(rig, job_id)).state == state

    await until(check)


async def test_heartbeats_keep_a_long_run_from_being_swept_and_it_then_succeeds(rig: Rig) -> None:
    rig.add("a")
    clock, ticker, gate = Offset(), Ticker(), Pause()
    rig.connector.hooks["changes"] = gate
    job_id = await enqueue(rig, "sync", "sync:live:1", clock)
    async with worker(rig, clock, ticker):
        await asyncio.wait_for(gate.reached.wait(), WAIT)
        await ticker.waits(1)
        for beat in range(20):
            clock.shift += timedelta(seconds=10)
            ticker.tick()
            await ticker.waits(beat + 2)  # the beat of this step is written
            now = clock()
            assert (await job_of(rig, job_id)).lease_until > now  # type: ignore[operator]
            assert await sweep_at(rig, now) == 0
        assert [s[1] for s in await run_states(rig)] == ["running"]
        gate.release()
        await job_in(rig, job_id, "succeeded")
    assert [(s[1], s[2]) for s in await run_states(rig)] == [("succeeded", 1)]


async def test_a_cancelled_worker_leaves_a_run_the_sweep_marks_only_after_lease_and_grace(
    rig: Rig,
) -> None:
    rig.add("a")
    clock, ticker, gate = Offset(), Ticker(), Pause()
    rig.connector.hooks["changes"] = gate
    job_id = await enqueue(rig, "sync", "sync:live:2", clock)
    async with worker(rig, clock, ticker) as task:
        await asyncio.wait_for(gate.reached.wait(), WAIT)
        task.cancel()  # a shutdown in the middle of the batch
        await asyncio.wait({task}, timeout=WAIT)
    leased = await job_of(rig, job_id)
    assert (leased.state, leased.attempts) == ("running", 1)
    expiry = leased.lease_until
    assert expiry is not None
    assert [s[1] for s in await run_states(rig)] == ["running"]
    assert await sweep_at(rig, expiry + GRACE - timedelta(seconds=1)) == 0
    assert await sweep_at(rig, expiry + GRACE) == 1
    assert await run_states(rig) == [("backfill", "failed", 1, {"error_class": "RunAbandoned"})]
    clock.shift = (expiry - datetime.now(UTC)) + timedelta(seconds=1)
    async with worker(rig, clock, Ticker()):
        await job_in(rig, job_id, "succeeded")
    assert (await job_of(rig, job_id)).attempts == 2
    assert [(s[1], s[2]) for s in await run_states(rig)] == [("failed", 1), ("succeeded", 2)]


async def test_a_reconcile_whose_run_was_swept_is_revived_by_the_next_attempt(rig: Rig) -> None:
    rig.add("a")
    clock, ticker, gate = Offset(), Ticker(), Pause()
    rig.connector.hooks["discovered"] = gate
    job_id = await enqueue(rig, "reconcile", "reconcile:live:3", clock)
    async with worker(rig, clock, ticker) as task:
        await asyncio.wait_for(gate.reached.wait(), WAIT)
        task.cancel()
        await asyncio.wait({task}, timeout=WAIT)
    expiry = (await job_of(rig, job_id)).lease_until
    assert expiry is not None
    assert await sweep_at(rig, expiry + GRACE) == 1
    assert [s[1] for s in await run_states(rig)] == ["failed"]
    clock.shift = (expiry - datetime.now(UTC)) + timedelta(seconds=1)
    async with worker(rig, clock, Ticker()):
        await job_in(rig, job_id, "succeeded")
    assert [(s[0], s[1], s[2]) for s in await run_states(rig)] == [("reconcile", "succeeded", 2)]


async def test_a_handler_that_lost_its_lease_is_fenced_out_and_the_work_is_done_once(
    rig: Rig,
) -> None:
    """The old handler holds the source's checkpoint lock inside its batch, so attempt 2 starts its
    run and then waits for the lock: the sweep marks the old row, not the new one."""
    rig.add("a")
    clock, gate = Offset(), Pause()
    rig.connector.hooks["changes"] = gate
    job_id = await enqueue(rig, "sync", "sync:live:4", clock)
    async with worker(rig, clock, Ticker()), worker(rig, clock, Ticker()):  # no heartbeat ticks
        await asyncio.wait_for(gate.reached.wait(), WAIT)
        clock.shift += timedelta(seconds=LEASE * 3)  # the lease ends; another worker takes over

        async def second_run_started() -> bool:
            return len(await run_states(rig)) == 2

        await until(second_run_started)
        assert (await job_of(rig, job_id)).attempts == 2
        assert await sweep_at(rig, clock()) == 1  # the old attempt's row only
        assert [(s[1], s[2]) for s in await run_states(rig)] == [("failed", 1), ("running", 2)]
        gate.release()  # the old handler goes on: its finish is fenced out
        await job_in(rig, job_id, "succeeded")
    states = await run_states(rig)
    assert [(s[1], s[2]) for s in states] == [("failed", 1), ("succeeded", 2)]
    assert states[0][3].get("error_class") == "RunAbandoned"
    assert (await job_of(rig, job_id)).attempts == 2
    assert await rig.one("SELECT count(*) FROM assets WHERE source_id = %s", rig.source_id) == 1
    assert await rig.one("SELECT count(*) FROM asset_revisions") == 1
