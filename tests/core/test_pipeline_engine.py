"""The engine with registrations: leased kinds, restart safety and the followers (M04-11 criteria
3, 4, 6, 8 and 11). Real PostgreSQL and the real worker; the connector and the store are fakes.
Synthetic data only; the queue's time is an offset the test moves, never a sleep.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import engine, engine_pipeline, job_registry, jobs, pipeline_trigger, worker
from brain.core.job_registry import AFTER_RUN, InvalidRegistration, JobHandler
from brain.core.job_types import LeaseLost
from brain.core.jobs import Job
from tests.core import pipeline_support as ps
from tests.core.engine_support import Pause, Rig
from tests.core.jobs_support import T0, AConn, FakeClock, Ticker
from tests.core.pipeline_support import KINDS, run_ids, triggers

pytestmark = pytest.mark.anyio
WAIT = 30.0


class Offset:
    """The queue's clock: real time plus an offset the test moves (leases and retries only)."""

    def __init__(self) -> None:
        self.shift = timedelta(0)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.shift


class Seen:
    def __init__(self) -> None:
        self.jobs: list[Job] = []

    def handler(self, kind: str, after: str | None = AFTER_RUN) -> JobHandler:
        async def run(job: Job) -> None:
            self.jobs.append(job)

        return JobHandler(kind, run, after)


@asynccontextmanager
async def working(rig: Rig, clock: Callable[[], datetime], **options: Any) -> AsyncIterator[None]:
    options.setdefault("poll_seconds", 0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run_worker(rig.env, stop, clock=clock, **options))
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(task, WAIT)


async def enqueue(rig: Rig, kind: str, key: str, clock: Callable[[], datetime]) -> UUID:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(
            conn, kind, {"source_id": str(rig.source_id)}, key, clock=clock, max_attempts=5
        )


async def state_of(rig: Rig, job_id: UUID) -> Job:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def until(check: Callable[[], Any], seconds: float = WAIT) -> None:
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.02)


async def job_in(rig: Rig, job_id: UUID, states: tuple[str, ...]) -> None:
    async def check() -> bool:
        return (await state_of(rig, job_id)).state in states

    await until(check)


async def pipeline_states(rig: Rig) -> list[tuple[str, str]]:
    return [(t[0], t[3]) for t in await triggers(rig)]


@pytest.fixture(autouse=True)
def reset_tracking() -> None:
    ps.TRACKED.clear()


# ---- criterion 3: the engine takes registrations ----------------------------------------------


async def test_a_registered_pipeline_kind_is_run_with_the_trigger_and_completed(rig: Rig) -> None:
    seen = Seen()
    rig.add("a")
    job_id = await enqueue(rig, "sync", "sync:one", Offset())
    async with working(rig, Offset(), extra=[seen.handler("extract")]):
        await job_in(rig, job_id, ("succeeded",))

        async def ran() -> bool:
            return len(seen.jobs) == 1

        await until(ran)
        [extract] = await triggers(rig)
        await job_in(rig, (await state_of_key(rig, extract[1])).id, ("succeeded",))
    [run] = await run_ids(rig, "succeeded")
    trigger = pipeline_trigger.trigger_payload(seen.jobs[0])
    assert (trigger.source_id, trigger.run_id) == (rig.source_id, run)
    assert seen.jobs[0].idempotency_key == pipeline_trigger.trigger_key("extract", run)


async def state_of_key(rig: Rig, key: str) -> Job:
    rows = await rig.rows("SELECT id FROM jobs WHERE idempotency_key = %s", key)
    return await state_of(rig, UUID(str(rows[0][0])))


async def test_the_engine_handlers_keep_their_two_keys_and_take_after_run(rig: Rig) -> None:
    assert sorted(engine.handlers(rig.env)) == ["reconcile", "sync"]
    assert sorted(engine.handlers(rig.env, after_run=("a",))) == ["reconcile", "sync"]
    registry = engine.build_registry(
        rig.env, (JobHandler("b", Seen().handler("b").handler), JobHandler("a", noop, AFTER_RUN))
    )
    assert registry.after_run == ("a",)
    assert sorted(registry.handlers) == ["a", "b", "reconcile", "sync"]


async def noop(job: Job) -> None:
    return None


async def test_a_job_of_a_kind_that_is_not_registered_is_never_leased(rig: Rig) -> None:
    """Mutation: lease with ``kinds=None`` (the job then spends an attempt and is failed)."""
    rig.add("a")
    mystery = await enqueue(rig, "mystery", "mystery:one", lambda: datetime.now(UTC) - timedelta(1))
    syncing = await enqueue(rig, "sync", "sync:one", Offset())
    async with working(rig, Offset(), extra=[Seen().handler("extract")]):
        await job_in(rig, syncing, ("succeeded",))
    job = await state_of(rig, mystery)
    assert (job.state, job.attempts, job.last_error) == ("queued", 0, None)


@pytest.mark.parametrize(
    "extra",
    [
        lambda: [JobHandler("a", noop, "ghost")],
        lambda: [JobHandler("a", noop), JobHandler("a", noop)],
        lambda: [JobHandler("a", noop, "b"), JobHandler("b", noop, "a")],
    ],
)
async def test_an_invalid_registration_is_raised_before_anything_is_leased(
    rig: Rig, extra: Callable[[], list[JobHandler]]
) -> None:
    rig.add("a")
    job_id = await enqueue(rig, "sync", "sync:one", Offset())
    stop = asyncio.Event()
    with pytest.raises(InvalidRegistration):
        await asyncio.wait_for(engine.serve(rig.env, stop, extra=extra()), WAIT)
    with pytest.raises(InvalidRegistration):
        await asyncio.wait_for(engine.run_worker(rig.env, stop, extra=extra()), WAIT)
    job = await state_of(rig, job_id)
    assert (job.state, job.attempts) == ("queued", 0)
    assert await rig.rows("SELECT count(*) FROM sync_runs") == [(0,)]


async def test_serve_runs_a_registered_kind(rig: Rig) -> None:
    seen = Seen()
    rig.add("a")
    job_id = await enqueue(rig, "sync", "sync:one", lambda: datetime.now(UTC) - timedelta(hours=3))
    stop = asyncio.Event()
    task = asyncio.create_task(engine.serve(rig.env, stop, extra=[seen.handler("extract")]))
    try:
        await job_in(rig, job_id, ("succeeded",))

        async def ran() -> bool:
            return bool(seen.jobs)

        await until(ran)
    finally:
        stop.set()
        await asyncio.wait_for(task, WAIT)


# ---- criterion 6 and 8: restart safety --------------------------------------------------------


def fail_complete_once(monkeypatch: pytest.MonkeyPatch, kind: str, error: Exception) -> list[int]:
    real = jobs.complete
    calls: list[int] = []

    async def complete(conn: Any, job: Job, **kwargs: Any) -> Job:
        if job.kind == kind and not calls:
            calls.append(job.attempts)
            raise error
        return await real(conn, job, **kwargs)

    monkeypatch.setattr(jobs, "complete", complete)
    return calls


async def test_a_reconcile_whose_complete_fails_is_run_again_and_leaves_one_trigger_per_kind(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a")
    calls = fail_complete_once(monkeypatch, "reconcile", LeaseLost("x"))
    clock = Offset()
    job_id = await enqueue(rig, "reconcile", "reconcile:one", clock)
    extra = [Seen().handler(kind) for kind in KINDS]
    async with working(rig, clock, extra=extra, lease_seconds=30.0, heartbeat_seconds=10.0):

        async def failed_once() -> bool:
            return bool(calls)

        await until(failed_once)
        assert (await state_of(rig, job_id)).state == "running"  # nothing was recorded
        clock.shift = timedelta(hours=1)  # past the lease
        await job_in(rig, job_id, ("succeeded",))
    assert (await state_of(rig, job_id)).attempts == 2
    assert len(await run_ids(rig)) == 1  # the retried reconcile reused its run row
    ps.track(rig)
    assert sorted(t[0] for t in await triggers(rig)) == sorted(KINDS)
    await ps.check_invariant()


async def test_a_worker_killed_in_a_batch_leaves_no_trigger_and_the_next_triggers_once(
    rig: Rig,
) -> None:
    rig.add("a")
    pause = Pause()
    rig.connector.hooks["changes"] = pause
    clock = Offset()
    job_id = await enqueue(rig, "sync", "sync:one", clock)
    extra = [Seen().handler(kind) for kind in KINDS]
    stop = asyncio.Event()
    first = asyncio.create_task(
        engine.run_worker(rig.env, stop, clock=clock, extra=extra, poll_seconds=0.01)
    )
    await asyncio.wait_for(pause.reached.wait(), WAIT)
    first.cancel()  # killed: nothing is recorded for the job
    with pytest.raises(asyncio.CancelledError):
        await first
    assert await triggers(rig) == []
    assert (await state_of(rig, job_id)).state == "running"
    clock.shift = timedelta(hours=1)
    async with working(rig, clock, extra=extra):
        await job_in(rig, job_id, ("succeeded",))
    succeeded = await run_ids(rig, "succeeded")
    assert len(succeeded) == 1
    assert len(await run_ids(rig)) == 2  # the killed run's row is left running (swept by M12-9)
    assert sorted((t[0], t[2]["run_id"]) for t in await triggers(rig)) == sorted(
        (kind, str(succeeded[0])) for kind in KINDS
    )


async def test_a_complete_that_fails_after_the_run_succeeded_keeps_its_triggers(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.add("a")
    calls = fail_complete_once(monkeypatch, "sync", psycopg.OperationalError("down"))
    clock = Offset()
    job_id = await enqueue(rig, "sync", "sync:one", clock)
    extra = [Seen().handler(kind) for kind in KINDS]
    async with working(rig, clock, extra=extra, lease_seconds=30.0, heartbeat_seconds=10.0):

        async def failed_once() -> bool:
            return bool(calls)

        await until(failed_once)
        first_run = (await run_ids(rig, "succeeded"))[0]
        assert len(await triggers(rig)) == 2  # the triggers of that run stay
        clock.shift = timedelta(hours=1)
        await job_in(rig, job_id, ("succeeded",))
    runs = await run_ids(rig, "succeeded")
    assert len(runs) == 2
    assert runs[0] == first_run  # the job ran again as a new sync run
    ps.track(rig)
    await ps.check_invariant()  # one job per kind for each run, never two for one run
    assert len(await triggers(rig)) == 4


async def test_trigger_jobs_queued_when_a_worker_stops_are_run_by_the_next_worker(rig: Rig) -> None:
    rig.add("a")
    await ps.sync(rig)  # a worker that stopped right after the run left its triggers queued
    assert {s for _, s in await pipeline_states(rig)} == {"queued"}
    seen = Seen()
    extra = [seen.handler(kind) for kind in KINDS]
    clock = Offset()
    async with working(rig, clock, extra=extra):

        async def done() -> bool:
            return {s for _, s in await pipeline_states(rig)} == {"succeeded"}

        await until(done)
    assert sorted(job.kind for job in seen.jobs) == sorted(KINDS)


# ---- criterion 11: followers ------------------------------------------------------------------

SOURCE = uuid4()


class Followers:
    """``a`` after ``run`` and ``b`` after ``a`` on the plain queue, with a controllable clock."""

    def __init__(self, pool: Any, conn: AConn, handler_a: Any = None) -> None:
        self.conn, self.pool = conn, pool
        self.clock = FakeClock()
        self.stop = asyncio.Event()
        self.ran: list[str] = []
        self.handler_a = handler_a

        async def run_a(job: Job) -> None:
            self.ran.append("a")
            if self.handler_a is not None:
                await self.handler_a(self, job)
            self.stop_after("a")

        async def run_b(job: Job) -> None:
            self.ran.append("b")
            self.stop_after("b")

        self.registry = job_registry.build(
            {}, [JobHandler("a", run_a, AFTER_RUN), JobHandler("b", run_b, "a")]
        )
        self.want: set[str] = set()

    def stop_after(self, kind: str) -> None:
        if set(self.ran) >= self.want:
            self.stop.set()

    async def add_a(self, run_id: UUID, key: str | None = None, **kw: Any) -> UUID:
        payload = {"source_id": str(SOURCE), "run_id": str(run_id)}
        return await jobs.enqueue(
            self.conn,
            "a",
            kw.pop("payload", payload),
            key or f"a-{uuid4()}",
            clock=self.clock,
            **kw,
        )

    async def go(self, want: set[str], **kw: Any) -> None:
        self.want = want
        ticker = Ticker()
        hook = engine_pipeline.followers_hook(self.registry, self.clock)
        await asyncio.wait_for(
            worker.run(
                self.pool.connection,
                self.registry.handlers,
                self.stop,
                clock=self.clock,
                sleep=ticker,
                poll_seconds=0.01,
                lease_seconds=30.0,
                on_complete=hook,
                **kw,
            ),
            WAIT,
        )

    async def b_jobs(self) -> list[tuple[str, dict[str, Any], str]]:
        cursor = await self.conn.execute(
            b"SELECT idempotency_key, payload, state FROM jobs WHERE kind = 'b' ORDER BY 1"
        )
        return [(r[0], r[1], r[2]) for r in await cursor.fetchall()]

    async def a_jobs(self) -> list[Job]:
        cursor = await self.conn.execute(b"SELECT id FROM jobs WHERE kind = 'a' ORDER BY id")
        return [await _get(self.conn, r[0]) for r in await cursor.fetchall()]


async def _get(conn: AConn, job_id: UUID) -> Job:
    found = await jobs.get(conn, job_id)
    assert found is not None
    return found


@pytest.fixture
def fol(pool: Any, jconn: AConn) -> Followers:
    return Followers(pool, jconn)


async def test_a_completed_job_enqueues_its_follower_for_the_same_run(fol: Followers) -> None:
    run = uuid4()
    await fol.add_a(run)
    await fol.go({"a", "b"})
    assert fol.ran == ["a", "b"]
    key = pipeline_trigger.trigger_key("b", run)
    assert await fol.b_jobs() == [
        (key, {"source_id": str(SOURCE), "run_id": str(run)}, "succeeded")
    ]


async def test_a_job_that_completes_twice_for_one_run_enqueues_one_follower(fol: Followers) -> None:
    run = uuid4()
    await fol.add_a(run)
    await fol.add_a(run)  # another job of the same kind and run
    await fol.go({"a", "b"})
    assert len(await fol.b_jobs()) == 1
    assert [j.state for j in await fol.a_jobs()].count("succeeded") >= 1


@pytest.mark.parametrize(("attempts", "state"), [(1, "dead"), (5, "failed")])
async def test_a_job_that_fails_or_dies_enqueues_no_follower(
    fol: Followers, attempts: int, state: str
) -> None:
    async def failing(f: Followers, job: Job) -> None:
        f.stop.set()
        raise ValueError("x")

    fol.handler_a = failing
    a_id = await fol.add_a(uuid4(), max_attempts=attempts)
    await fol.go({"a"})
    assert (await _get(fol.conn, a_id)).state == state
    assert await fol.b_jobs() == []


async def test_a_job_whose_lease_was_lost_enqueues_no_follower(fol: Followers) -> None:
    """Mutation: enqueue the followers after the transaction of ``complete``."""

    async def slow(f: Followers, job: Job) -> None:
        f.clock.advance(100)  # past the lease: complete raises LeaseLost

    fol.handler_a = slow
    a_id = await fol.add_a(uuid4())
    await fol.go({"a"})
    assert await fol.b_jobs() == []
    assert (await _get(fol.conn, a_id)).state == "running"


async def test_a_fault_in_the_hook_fails_the_job_and_leaves_no_follower(
    fol: Followers, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pipeline_trigger.enqueue_after_run

    async def then_fault(*args: Any, **kwargs: Any) -> None:
        await real(*args, **kwargs)
        raise RuntimeError("LEAK-CANARY-TEXT")

    monkeypatch.setattr(pipeline_trigger, "enqueue_after_run", then_fault)
    a_id = await fol.add_a(uuid4())
    await fol.go({"a"})
    job = await _get(fol.conn, a_id)
    assert (job.state, job.last_error) == ("failed", "RuntimeError")
    assert await fol.b_jobs() == []


async def test_a_pipeline_job_with_a_bad_payload_is_failed_not_completed(fol: Followers) -> None:
    a_id = await fol.add_a(uuid4(), payload={"source_id": "x"})
    await fol.go({"a"})
    job = await _get(fol.conn, a_id)
    assert (job.state, job.last_error) == ("failed", "InvalidJob")
    assert await fol.b_jobs() == []


async def test_a_core_job_enqueues_no_follower_and_its_payload_is_not_parsed(
    fol: Followers,
) -> None:
    hook = engine_pipeline.followers_hook(fol.registry, fol.clock)
    job = Job(uuid4(), "sync", {"source_id": "x"}, "k", "running", 1, 5, T0, "w", T0, None, T0, T0)
    await hook(fol.conn, job)  # no followers: nothing is parsed or enqueued
    assert await fol.b_jobs() == []
