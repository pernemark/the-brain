"""Job time per source (M12-21 criteria 1 to 6). Real PostgreSQL, the real worker, an injected
clock. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import AsyncConnectionPool

from brain.core import jobs, worker
from brain.core.catalog import sources
from brain.core.job_types import Job
from tests.core.jobs_support import LEAK, AConn, FakeClock, Ticker, scalar, snapshot, unique_kind

pytestmark = pytest.mark.anyio
Handler = Callable[[Job], Awaitable[None]]
Pool = AsyncConnectionPool[AConn]
WAIT = 20.0


async def never(seconds: float) -> None:
    await asyncio.Event().wait()


async def a_source(conn: AConn) -> UUID:
    name = f"cost-{uuid4()}"
    created = await sources.upsert(conn, name=name, connector_type="fake")
    return created.id


async def add(conn: AConn, clock: FakeClock, kind: str, payload: dict[str, Any], **kw: Any) -> UUID:
    return await jobs.enqueue(conn, kind, payload, f"key-{uuid4()}", None, clock=clock, **kw)


async def attempt(
    pool: Pool,
    clock: FakeClock,
    kind: str,
    handler: Handler | None = None,
    *,
    seconds: float = 0,
    error: Exception | None = None,
    **kw: Any,
) -> None:
    """One worker that runs one job of ``kind`` and stops."""
    stop = asyncio.Event()

    async def run_one(job: Job) -> None:
        stop.set()
        if handler is not None:
            await handler(job)
        clock.advance(seconds)
        if error is not None:
            raise error

    kw.setdefault("sleep", never)
    await asyncio.wait_for(
        worker.run(
            pool.connection,
            {kind: run_one},
            stop,
            kinds=[kind],
            clock=clock,
            poll_seconds=0.01,
            **kw,
        ),
        WAIT,
    )


async def totals(conn: AConn, source_id: UUID) -> dict[tuple[str, str], tuple[int, float]]:
    cursor = await conn.execute(
        "SELECT kind, outcome, attempts, seconds FROM job_costs WHERE source_id = %s", (source_id,)
    )
    return {(row[0], row[1]): (row[2], row[3]) for row in await cursor.fetchall()}


async def test_failed_and_succeeded_attempts_are_summed_exactly(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)}, max_attempts=3)
    for seconds, error in ((3.0, RuntimeError("x")), (5.0, RuntimeError("x")), (7.5, None)):
        clock.advance(10_000)  # waiting in the queue and between attempts is not counted
        await attempt(pool, clock, kind, seconds=seconds, error=error)
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == "succeeded"
    assert await totals(jconn, source_id) == {
        (kind, "failed"): (2, 8.0),
        (kind, "succeeded"): (1, 7.5),
    }


async def test_a_last_attempt_that_ends_dead_is_failed(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)}, max_attempts=1)
    await attempt(pool, clock, kind, seconds=2, error=RuntimeError("x"))
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == "dead"
    assert await totals(jconn, source_id) == {(kind, "failed"): (1, 2.0)}


async def test_a_clock_that_goes_back_counts_zero(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    await add(jconn, clock, kind, {"source_id": str(source_id)})
    await attempt(pool, clock, kind, seconds=-5)
    assert await totals(jconn, source_id) == {(kind, "succeeded"): (1, 0.0)}


async def test_heartbeats_do_not_shorten_the_time(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    await add(jconn, clock, kind, {"source_id": str(source_id)})
    ticker = Ticker()

    async def handler(job: Job) -> None:
        await ticker.waits(1)
        clock.advance(10)
        ticker.tick()
        await ticker.waits(2)  # the beat is written

    await attempt(pool, clock, kind, handler, seconds=5, sleep=ticker, lease_seconds=60)
    assert await totals(jconn, source_id) == {(kind, "succeeded"): (1, 15.0)}


async def test_a_completion_hook_that_raises_gives_one_failed_attempt(
    pool: Pool, jconn: AConn
) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    await add(jconn, clock, kind, {"source_id": str(source_id)})

    async def hook(conn: AConn, job: Job) -> None:
        raise RuntimeError("x")

    await attempt(pool, clock, kind, seconds=1, on_complete=hook)
    assert await totals(jconn, source_id) == {(kind, "failed"): (1, 1.0)}


@pytest.mark.parametrize("error", [None, RuntimeError("x")])
@pytest.mark.parametrize("lost", ["expired", "taken"])
async def test_a_lost_or_expired_lease_records_nothing(
    pool: Pool, jconn: AConn, lost: str, error: Exception | None
) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)})
    before: list[tuple[Any, ...]] = []

    async def handler(job: Job) -> None:
        if lost == "expired":
            clock.advance(10_000)
        else:
            await jconn.execute("UPDATE jobs SET lease_owner = 'other' WHERE id = %s", (job_id,))
        before.append(await snapshot(jconn, job_id))

    await attempt(pool, clock, kind, handler, error=error)
    assert await snapshot(jconn, job_id) == before[0]
    assert await totals(jconn, source_id) == {}


async def test_a_cancelled_worker_records_nothing(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)})
    started = asyncio.Event()

    async def handler(job: Job) -> None:
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(
        worker.run(
            pool.connection,
            {kind: handler},
            asyncio.Event(),
            kinds=[kind],
            clock=clock,
            sleep=never,
        )
    )
    await asyncio.wait_for(started.wait(), WAIT)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == "running"
    assert await totals(jconn, source_id) == {}


async def test_a_commit_that_fails_counts_nothing(pool: Pool, jconn: AConn) -> None:
    """The record is in the job's transaction: it goes when that commit fails."""
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)})
    await jconn.execute(
        "CREATE FUNCTION m1221_refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'refused'; END $$"
    )
    await jconn.execute(
        "CREATE CONSTRAINT TRIGGER m1221_refuse AFTER UPDATE ON jobs DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW WHEN (NEW.state = 'succeeded') EXECUTE FUNCTION m1221_refuse()"
    )
    try:
        await attempt(pool, clock, kind, seconds=1)
    finally:
        await jconn.execute("DROP TRIGGER m1221_refuse ON jobs")
        await jconn.execute("DROP FUNCTION m1221_refuse")
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == "running"
    assert await totals(jconn, source_id) == {}


@pytest.mark.parametrize("error", [None, RuntimeError("x")])
async def test_the_outcome_is_not_committed_before_the_record(
    pool: Pool,
    jconn: AConn,
    open_connection: Callable[[], Awaitable[AConn]],
    error: Exception | None,
) -> None:
    """The record is the last statement of the job's transaction: while it waits for the row,
    nobody sees the job's outcome."""
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)})
    outcome = "succeeded" if error is None else "failed"
    await jconn.execute(
        "INSERT INTO job_costs VALUES (%s, %s, %s, 0, 0)", (source_id, kind, outcome)
    )
    holder = await open_connection()
    async with holder.transaction():
        await holder.execute(
            "SELECT 1 FROM job_costs WHERE source_id = %s FOR UPDATE", (source_id,)
        )
        task = asyncio.create_task(attempt(pool, clock, kind, error=error))
        async with asyncio.timeout(WAIT):
            while not await scalar(
                jconn,
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND wait_event_type = 'Lock' AND query LIKE 'INSERT INTO job_costs%%'",
            ):
                await asyncio.sleep(0.01)
        assert await scalar(jconn, "SELECT state FROM jobs WHERE id = %s", job_id) == "running"
    await asyncio.wait_for(task, WAIT)
    assert await scalar(jconn, "SELECT state FROM jobs WHERE id = %s", job_id) == outcome
    assert await totals(jconn, source_id) == {(kind, outcome): (1, 0.0)}


@pytest.mark.parametrize("error", [None, RuntimeError(LEAK)])
async def test_a_record_that_fails_does_not_fail_the_job(
    pool: Pool, jconn: AConn, error: Exception | None, caplog: pytest.LogCaptureFixture
) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)})
    follower = f"follower-{uuid4()}"

    async def hook(conn: AConn, job: Job) -> None:
        await jobs.enqueue(conn, follower, {}, f"key-{uuid4()}", None, clock=clock)

    await jconn.execute(
        "CREATE FUNCTION m1221_boom() RETURNS trigger LANGUAGE plpgsql AS "
        f"$$ BEGIN RAISE EXCEPTION '{LEAK}'; END $$"
    )
    await jconn.execute(
        "CREATE TRIGGER m1221_boom BEFORE INSERT ON job_costs "
        "FOR EACH ROW EXECUTE FUNCTION m1221_boom()"
    )
    try:
        with caplog.at_level(logging.DEBUG, logger="brain.core.job_costs"):
            await attempt(pool, clock, kind, error=error, on_complete=hook)
    finally:
        await jconn.execute("DROP TRIGGER m1221_boom ON job_costs")
        await jconn.execute("DROP FUNCTION m1221_boom")
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == ("succeeded" if error is None else "failed")
    queued = await scalar(jconn, "SELECT count(*) FROM jobs WHERE kind = %s", follower)
    assert queued == (1 if error is None else 0)
    records = [r for r in caplog.records if r.name == "brain.core.job_costs"]
    assert [(r.getMessage(), r.__dict__["fields"], r.exc_info) for r in records] == [
        ("job cost not recorded", {"error_class": "RaiseException", "kind": kind}, None)
    ]
    assert await totals(jconn, source_id) == {}


@pytest.mark.parametrize("shape", ["none", "upper", "number", "text", "unknown", "braces"])
async def test_a_payload_that_names_no_source_is_not_counted(
    pool: Pool, jconn: AConn, shape: str, caplog: pytest.LogCaptureFixture
) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    values: dict[str, Any] = {
        "upper": str(source_id).upper(),
        "number": 5,
        "text": "not-a-source",
        "unknown": str(uuid4()),
        "braces": "{" + str(source_id) + "}",
    }
    payload = {} if shape == "none" else {"source_id": values[shape]}
    job_id = await add(jconn, clock, kind, payload)
    with caplog.at_level(logging.DEBUG, logger="brain.core.job_costs"):
        await attempt(pool, clock, kind, seconds=1)
    found = await jobs.get(jconn, job_id)
    assert found is not None
    assert found.state == "succeeded"
    assert await scalar(jconn, "SELECT count(*) FROM job_costs WHERE kind = %s", kind) == 0
    assert [r for r in caplog.records if r.name == "brain.core.job_costs"] == []


async def test_a_job_without_a_handler_is_a_failed_attempt(pool: Pool, jconn: AConn) -> None:
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    job_id = await add(jconn, clock, kind, {"source_id": str(source_id)}, max_attempts=1)
    stop = asyncio.Event()
    task = asyncio.create_task(
        worker.run(pool.connection, {}, stop, kinds=[kind], clock=clock, poll_seconds=0.01)
    )
    async with asyncio.timeout(WAIT):
        while await scalar(jconn, "SELECT state FROM jobs WHERE id = %s", job_id) != "dead":
            await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, WAIT)
    assert await totals(jconn, source_id) == {(kind, "failed"): (1, 0.0)}


async def test_eight_runners_on_one_source_and_kind_give_exact_totals(
    pool: Pool, jconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    runners, rounds = 8, 4
    clock, kind, source_id = FakeClock(), unique_kind(), await a_source(jconn)
    for _ in range(runners * rounds):
        await add(jconn, clock, kind, {"source_id": str(source_id)})
    gate, after = asyncio.Barrier(runners), asyncio.Barrier(runners)
    stop = asyncio.Event()
    done = 0

    async def handler(job: Job) -> None:
        nonlocal done
        if await gate.wait() == 0:
            clock.advance(7)
        await after.wait()  # all eight end together and meet at the shared row
        done += 1
        if done == runners * rounds:
            stop.set()

    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(
            worker.run(
                pool.connection,
                {kind: handler},
                stop,
                kinds=[kind],
                clock=clock,
                sleep=never,
                concurrency=runners,
                poll_seconds=0.01,
            ),
            WAIT,
        )
    expected = (runners * rounds, 7.0 * runners * rounds)
    assert await totals(jconn, source_id) == {(kind, "succeeded"): expected}
    assert caplog.records == []  # no deadlock, no lost record
