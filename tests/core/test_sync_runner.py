"""The runner that takes syncs only, beside the general ones (M12-51 criteria 1 to 4, 6 and 7):
``engine.run_worker`` on real PostgreSQL with handlers that the test holds and ends, never time.
Synthetic data only.

A job that must not be leased is shown by one that was due after it and is leased all the same: the
queue is in order, so the runner that took the later one had passed the earlier one over.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.core import engine, ingest, jobs, reconcile
from brain.core.catalog import sources
from brain.core.engine_env import Env
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job
from brain.testing.fake_content_store import FakeContentStore
from tests.core.engine_support import Rig, make_rig
from tests.core.jobs_support import FakeClock, scalar

pytestmark = pytest.mark.anyio

A, B, C = str(uuid4()), str(uuid4()), str(uuid4())
EXTRACT = "extract"
WAIT = 20.0


async def eventually(found: Callable[[], bool]) -> None:
    async with asyncio.timeout(WAIT):
        while not found():
            await asyncio.sleep(0.002)


class Held:
    """The handlers: each job runs until the test ends it. A job is named by its key."""

    def __init__(self) -> None:
        self.started: list[str] = []
        self.ended: list[str] = []
        self.cancelled: list[str] = []
        self.active: set[str] = set()
        self._gates: dict[str, asyncio.Event] = {}

    def _gate(self, name: str) -> asyncio.Event:
        return self._gates.setdefault(name, asyncio.Event())

    async def __call__(self, job: Job) -> None:
        name = job.idempotency_key
        self.started.append(name)
        self.active.add(name)
        try:
            await self._gate(name).wait()
            self.ended.append(name)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        finally:
            self.active.discard(name)

    async def runs(self, *names: str) -> None:
        await eventually(lambda: set(names) <= set(self.started))

    def release(self, name: str) -> None:
        self._gate(name).set()

    async def end(self, *names: str) -> None:
        for name in names:
            self.release(name)
        await eventually(lambda: set(names) <= set(self.ended))


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> Held:
    handlers = Held()

    async def run(_env: Env, job: Job, **_kwargs: Any) -> None:
        await handlers(job)

    monkeypatch.setattr(ingest, "sync", run)
    monkeypatch.setattr(reconcile, "reconcile", run)
    return handlers


class World:
    def __init__(self, held: Held, env: Env, pool: Any, conn: Any) -> None:
        self.held, self.env, self.pool, self.conn = held, env, pool, conn
        self.clock = FakeClock()
        self.stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def add(self, kind: str, source: str, name: str, **kwargs: Any) -> str:
        """Each job is due a little after the one added before it."""
        self.clock.advance(0.001)
        await jobs.enqueue(self.conn, kind, {"source_id": source}, name, clock=self.clock, **kwargs)
        return name

    async def state(self, name: str) -> str:
        return str(
            await scalar(self.conn, "SELECT state FROM jobs WHERE idempotency_key = %s", name)
        )

    def start(self) -> None:
        async def never(_seconds: float) -> None:  # no heartbeat: the clock is the test's
            await asyncio.Event().wait()

        self.task = asyncio.create_task(
            engine.run_worker(
                self.env,
                self.stop,
                extra=(JobHandler(EXTRACT, self.held),),
                clock=self.clock,
                sleep=never,
                lease_seconds=86_400,
                poll_seconds=0.001,
            )
        )

    async def finish(self) -> None:
        assert self.task is not None
        self.stop.set()
        async with asyncio.timeout(WAIT):
            while not self.task.done():  # a runner that was asking may still start a job
                for name in list(self.held.started):
                    self.held.release(name)
                await asyncio.wait({self.task}, timeout=0.005)
        await self.task


@asynccontextmanager
async def working(
    held: Held, url: str, conn: Any, *, concurrency: int = 1, start: bool = True
) -> AsyncIterator[World]:
    pool: Any = AsyncConnectionPool(url, min_size=1, max_size=10, timeout=10, open=False)
    await pool.open(wait=True)
    settings = Settings.model_validate({"worker_concurrency": concurrency})
    world = World(
        held,
        Env(settings, pool.connection, FakeContentStore(pool.connection), FakeClock()),
        pool,
        conn,
    )
    try:
        if start:
            world.start()
        yield world
        if world.task is not None and not world.task.done():
            await world.finish()
    finally:
        if world.task is not None and not world.task.done():
            world.task.cancel()
            await asyncio.gather(world.task, return_exceptions=True)
        await pool.close()


# --- criterion 1: the other sources go on -----------------------------------------------------


async def test_a_held_reconcile_does_not_hold_up_the_syncs_of_another_source(
    held: Held, jobs_url: str, jconn: Any
) -> None:
    """Red on ``main``. Mutations: the extra runner takes every kind; it is left out; the hour is
    zero (the syncs of B would wait for B's reconcile)."""
    async with working(held, jobs_url, jconn) as w:
        await w.add("reconcile", A, "reconcile-a")
        await held.runs("reconcile-a")
        await w.add("reconcile", B, "reconcile-b")
        await w.add(EXTRACT, B, "extract-b")
        for name in ("sync-b1", "sync-b2"):
            await w.add("sync", B, name)
            await held.runs(name)
            await held.end(name)
        assert held.started == ["reconcile-a", "sync-b1", "sync-b2"]
        assert await w.state("reconcile-b") == "queued"
        assert await w.state("extract-b") == "queued"


# --- criterion 2: the general runner takes syncs too, the extra one nothing else --------------


async def test_the_general_runner_takes_syncs_and_the_extra_one_nothing_else(
    held: Held, jobs_url: str, jconn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutations: the general runner no longer takes ``sync``; the extra runner takes every
    kind."""
    polls: Counter[tuple[str, ...]] = Counter()
    original = jobs.lease

    async def counted(conn: Any, owner: str, kinds: Any, *args: Any, **kwargs: Any) -> Any:
        polls[tuple(kinds)] += 1
        return await original(conn, owner, kinds, *args, **kwargs)

    monkeypatch.setattr(jobs, "lease", counted)
    async with working(held, jobs_url, jconn) as w:
        await w.add("sync", A, "sync-a")
        await w.add("sync", B, "sync-b")
        await held.runs("sync-a", "sync-b")
        await held.end("sync-a", "sync-b")
        await w.add(EXTRACT, A, "extract-1")
        await w.add(EXTRACT, B, "extract-2")
        await held.runs("extract-1")
        asked = polls[("sync",)]
        await eventually(lambda: polls[("sync",)] >= asked + 3)
        assert "extract-2" not in held.started


# --- criterion 3: one source, one job ---------------------------------------------------------


@pytest.mark.parametrize("concurrency", [1, 3])
async def test_a_sync_waits_for_the_reconcile_of_its_source(
    held: Held, jobs_url: str, jconn: Any, concurrency: int
) -> None:
    async with working(held, jobs_url, jconn, concurrency=concurrency) as w:
        await w.add("reconcile", A, "reconcile-a")
        await held.runs("reconcile-a")
        await w.add("sync", A, "sync-a")
        await w.add("sync", C, "sync-c")
        await held.runs("sync-c")
        await held.end("sync-c")
        if concurrency > 1:
            await w.add(EXTRACT, A, "extract-a")
            await held.runs("extract-a")
        assert "sync-a" not in held.started
        await held.end("reconcile-a")
        await held.runs("sync-a")


@pytest.mark.parametrize("concurrency", [1, 3])
@pytest.mark.parametrize("waiting", ["reconcile", "sync"])
async def test_a_job_waits_for_the_sync_of_its_source(
    held: Held, jobs_url: str, jconn: Any, concurrency: int, waiting: str
) -> None:
    """Mutation: the rule for the extra runner alone."""
    async with working(held, jobs_url, jconn, concurrency=concurrency) as w:
        # The general runner is busy, so the sync of A is the extra runner's.
        await w.add(EXTRACT, B, "blocker")
        await held.runs("blocker")
        await w.add("sync", A, "first")
        await held.runs("first")
        await held.end("blocker")
        await w.add(waiting, A, "second")
        await w.add(EXTRACT, A, "extract-a")
        await held.runs("extract-a")
        assert "second" not in held.started
        await held.end("extract-a", "first")
        await held.runs("second")


async def test_two_runners_that_ask_at_the_same_moment_never_take_one_source_twice(
    held: Held, jobs_url: str, jconn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """100 times. Each lease is committed late, so that a second one which did not wait for its
    turn would read the queue before the first is there. Mutation: no turn of the runners."""
    original = jobs.lease

    async def slow(conn: Any, *args: Any, **kwargs: Any) -> Any:
        async with conn.transaction():
            job = await original(conn, *args, **kwargs)
            await asyncio.sleep(0.005)
        return job

    monkeypatch.setattr(jobs, "lease", slow)
    async with working(held, jobs_url, jconn) as w:
        for number in range(100):
            names = [f"first-{number}", f"second-{number}"]
            async with jconn.transaction():  # both become visible at once
                for name in names:
                    await w.add("sync", A, name)
            await held.runs(names[0])
            await w.add("sync", B, f"probe-{number}")
            await held.runs(f"probe-{number}")
            assert held.active == {names[0], f"probe-{number}"}
            await held.end(names[0], f"probe-{number}")
            await held.runs(names[1])
            await held.end(names[1])


# --- criterion 4: a reconcile gets its turn ---------------------------------------------------


async def test_syncs_go_on_for_an_hour_and_then_wait_for_the_reconcile(
    held: Held, jobs_url: str, jconn: Any
) -> None:
    """The general runner is busy at every gap, and each sync of A has the next one due before it
    ends. Mutation: no hour."""
    async with working(held, jobs_url, jconn) as w:
        await w.add(EXTRACT, B, "blocker")
        await held.runs("blocker")
        await w.add("reconcile", A, "reconcile-a")
        await w.add("sync", A, "sync-1")
        await held.runs("sync-1")
        w.clock.advance(3000)
        await w.add("sync", A, "sync-2")
        await held.end("sync-1")
        await held.runs("sync-2")
        w.clock.advance(600)  # the reconcile has been due for the hour
        await w.add("sync", A, "sync-3")
        await w.add("sync", C, "sync-c1")
        await held.end("sync-2")
        await held.runs("sync-c1")
        await held.end("sync-c1")
        await w.add("sync", C, "sync-c2")
        await held.runs("sync-c2")
        assert "sync-3" not in held.started
        await held.end("sync-c2", "blocker")
        await held.runs("reconcile-a")
        await w.add("sync", C, "sync-c3")
        await held.runs("sync-c3")
        assert "sync-3" not in held.started
        await held.end("sync-c3", "reconcile-a")
        await held.runs("sync-3")


@pytest.mark.parametrize("reconcile_state", ["queued", "running"])
async def test_a_free_general_runner_takes_the_reconcile_before_older_syncs(
    held: Held, jobs_url: str, jconn: Any, reconcile_state: str
) -> None:
    """A failed sync's retry and the next sync, both due before the reconcile; and the same with a
    reconcile whose lease has ended. Mutations: the hour for the extra runner alone; for a queued
    reconcile only."""
    async with working(held, jobs_url, jconn, start=False) as w:
        now = w.clock.now
        await w.add(EXTRACT, B, "blocker", run_after=now - timedelta(hours=9))
        await w.add("sync", A, "retry", run_after=now - timedelta(hours=3))
        await w.add("sync", A, "next", run_after=now - timedelta(hours=2))
        await jconn.execute(
            "UPDATE jobs SET state = 'failed', attempts = 1 WHERE idempotency_key = 'retry'"
        )
        await w.add("reconcile", A, "reconcile-a", run_after=now - timedelta(minutes=61))
        if reconcile_state == "running":
            await jconn.execute(
                "UPDATE jobs SET state = 'running', attempts = 1, lease_owner = 'gone', "
                "lease_until = %s WHERE idempotency_key = 'reconcile-a'",
                (now - timedelta(minutes=1),),
            )
        w.start()
        await held.runs("blocker")
        await w.add("sync", C, "sync-c")
        await held.runs("sync-c")
        assert held.started == ["blocker", "sync-c"]
        await held.end("blocker")
        await held.runs("reconcile-a")
        assert {"retry", "next"}.isdisjoint(held.started)
        await held.end("sync-c", "reconcile-a")
        await held.runs("retry")


# --- criterion 7: stop and cancel with both runners busy --------------------------------------


async def test_a_stop_lets_both_runners_finish_and_leases_nothing_more(
    held: Held, jobs_url: str, jconn: Any
) -> None:
    async with working(held, jobs_url, jconn) as w:
        await w.add("reconcile", A, "reconcile-a")
        await w.add("sync", B, "sync-b")
        await held.runs("reconcile-a", "sync-b")
        w.stop.set()
        await w.add("sync", C, "late")
        assert w.task is not None
        assert not w.task.done()
        await held.end("reconcile-a", "sync-b")
        await asyncio.wait_for(w.task, WAIT)
        assert [await w.state(n) for n in ("reconcile-a", "sync-b")] == ["succeeded"] * 2
        assert await w.state("late") == "queued"


async def test_a_cancel_ends_both_handlers_and_leaves_no_task_and_no_connection(
    held: Held, jobs_url: str, jconn: Any
) -> None:
    async with working(held, jobs_url, jconn, start=False) as w:
        before = asyncio.all_tasks()
        w.start()
        await w.add("reconcile", A, "reconcile-a")
        await w.add("sync", B, "sync-b")
        await held.runs("reconcile-a", "sync-b")
        assert w.task is not None
        w.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await w.task
        assert sorted(held.cancelled) == ["reconcile-a", "sync-b"]
        assert [await w.state(n) for n in ("reconcile-a", "sync-b")] == ["running"] * 2
        await eventually(lambda: len(asyncio.all_tasks() - before) == 0)
        stats = w.pool.get_stats()
        assert stats["pool_available"] == stats["pool_size"]
        assert stats.get("requests_waiting", 0) == 0


# --- criterion 6: the smallest pool, both handlers storing ------------------------------------


async def lease_times(rig: Rig) -> dict[UUID, Any]:
    return dict(await rig.rows("SELECT id, lease_until FROM jobs WHERE state = 'running'"))


async def test_both_handlers_store_content_and_beat_with_a_pool_of_four(engine_url: str) -> None:
    """Both batches are open at once, each with an object stored; a heartbeat of each moves its
    lease; both end. No pool time-out, no deadlock."""
    async with make_rig(engine_url, pool_max=4) as rig:
        rig.add("a", b"one", "g")
        rig.add("b", b"two", "g")
        async with rig.pool.connection() as conn:
            other = await sources.upsert(
                conn,
                name=f"{rig.connector_type}-second",
                connector_type=rig.connector_type,
                schedule="*/5 * * * *",
                reconcile_schedule="0 3 * * *",
            )
        arrived: list[str] = []
        ticks: asyncio.Queue[None] = asyncio.Queue()
        release = asyncio.Event()

        async def second_item(ext: str) -> None:
            if ext == "b":  # "a" of this source is stored; the batch is open
                arrived.append(ext)
                await release.wait()

        rig.connector.hooks["fetch"] = second_item

        async def sleep(_seconds: float) -> None:
            await ticks.get()

        async with rig.pool.connection() as conn:
            for source_id in (rig.source_id, other.id):
                await jobs.enqueue(conn, "sync", {"source_id": str(source_id)}, f"s:{source_id}")
        stop = asyncio.Event()
        task = asyncio.create_task(
            engine.run_worker(
                rig.env,
                stop,
                clock=lambda: datetime.now(UTC),
                sleep=sleep,
                heartbeat_seconds=5,
                lease_seconds=30,
                poll_seconds=0.01,
            )
        )
        try:
            async with asyncio.timeout(WAIT):
                while len(arrived) < 2:
                    await asyncio.sleep(0.01)
            assert (await rig.rows("SELECT count(*) FROM content_objects"))[0][
                0
            ] == 1  # one content
            before = await lease_times(rig)
            assert len(before) == 2
            async with asyncio.timeout(WAIT):
                while True:
                    now = await lease_times(rig)
                    if all(now[job] > before[job] for job in before):
                        break
                    ticks.put_nowait(None)
                    await asyncio.sleep(0.02)
        finally:
            release.set()
            stop.set()
            await asyncio.wait_for(task, WAIT)
        states = await rig.rows("SELECT state FROM jobs WHERE kind = 'sync'")
        assert states == [("succeeded",), ("succeeded",)]
