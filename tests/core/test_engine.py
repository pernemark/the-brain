"""The engine: the worker with the ``sync`` and ``reconcile`` handlers, the pool rule, the
checkpoint lock between two syncs and the scheduler together (M02-5 criteria 1, 2, 7; M02-9 4;
M02-10 10; M02-11 1, 2, 4). Real PostgreSQL and the real worker; the connector and the store are
fakes. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core import engine, jobs
from brain.core.catalog import assets
from brain.core.engine_errors import PoolTooSmall
from brain.core.job_types import Job
from tests.core.engine_support import Pause, Rig, make_rig

pytestmark = pytest.mark.anyio


class Poisoned(Exception):
    pass


def real_clock() -> datetime:
    return datetime.now(UTC)


async def enqueue(rig: Rig, kind: str, key: str, *, max_attempts: int = 5) -> UUID:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(
            conn,
            kind,
            {"source_id": str(rig.source_id)},
            key,
            max_attempts=max_attempts,
            clock=real_clock,
        )


async def job_of(rig: Rig, job_id: UUID) -> Job:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def wait_for(rig: Rig, job_id: UUID, states: tuple[str, ...], seconds: float = 30) -> Job:
    async with asyncio.timeout(seconds):
        while True:
            job = await job_of(rig, job_id)
            if job.state in states:
                return job
            await asyncio.sleep(0.02)


@asynccontextmanager
async def working(rig: Rig, **options: Any) -> AsyncIterator[asyncio.Event]:
    """The real worker (``engine.run_worker``) in the background until the block ends."""
    options.setdefault("clock", real_clock)
    options.setdefault("poll_seconds", 0.01)
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run_worker(rig.env, stop, **options))
    try:
        yield stop
    finally:
        stop.set()
        await task


def raising(original: Callable[..., Any], when: Callable[..., bool], error: Exception) -> Any:
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        if when(*args, **kwargs):
            raise error
        return await original(*args, **kwargs)

    return wrapper


# --- criterion 7 and M02-4: the retries of a job that always fails ---------------------------


async def test_a_deletion_that_raises_on_every_attempt_makes_the_job_dead(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run by the real worker with its retries (M02-4): after ``max_attempts`` the job is
    ``dead``, the checkpoint has not moved, every run row has a failed status and the asset's
    current evidence is ``error``. Mutation: a handler that completes the job on failure."""
    rig.add("a", b"one", "g")
    await rig.sync()
    rig.backend.delete("a")
    monkeypatch.setattr(
        assets,
        "apply_change",
        raising(assets.apply_change, lambda _c, change: change.kind == "deleted", Poisoned("x")),
    )
    offset = timedelta(0)

    def clock() -> datetime:  # the queue's time: real, and later after each failed attempt
        return datetime.now(UTC) + offset

    job_id = await enqueue(rig, "sync", "sync:poisoned", max_attempts=2)
    async with working(rig, clock=clock, heartbeat_seconds=5, lease_seconds=30):
        async with asyncio.timeout(30):
            while True:
                job = await job_of(rig, job_id)
                if job.state == "dead":
                    break
                if job.state in ("queued", "failed"):
                    offset = timedelta(hours=2 * job.attempts)  # past the retry delay
                await asyncio.sleep(0.05)
    assert job.last_error == "Poisoned"
    assert job.attempts == 2
    assert await rig.checkpoint() == "1"
    assert [run[1] for run in (await rig.runs())[1:]] == ["failed", "failed"]
    assert await rig.current_evidence("a") == ("error", [])


async def test_a_sync_job_and_a_reconcile_job_run_through_the_worker(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    sync_job = await enqueue(rig, "sync", "sync:one")
    async with working(rig):
        await wait_for(rig, sync_job, ("succeeded",))
        rig.add("b", b"two", "g")
        rig.backend.delete("a")
        reconcile_job = await enqueue(rig, "reconcile", "reconcile:one")
        await wait_for(rig, reconcile_job, ("succeeded",))
    assert [run[:2] for run in await rig.runs()] == [
        ("backfill", "succeeded"),
        ("reconcile", "succeeded"),
    ]
    assert (await rig.asset("a"))[2] is True
    assert (await rig.asset("b"))[2] is False


# --- M02-11 4: the kinds ---------------------------------------------------------------------


async def test_a_job_of_another_kind_is_never_leased(rig: Rig) -> None:
    """Mutation: the worker passes ``kinds=None`` (the job is leased and fails ``no handler``)."""
    other = await enqueue(rig, "export", "export:one")
    rig.add("a", b"one", "g")
    sync_job = await enqueue(rig, "sync", "sync:one")
    async with working(rig):
        await wait_for(rig, sync_job, ("succeeded",))  # the worker has polled by now
        await asyncio.sleep(0.1)
    job = await job_of(rig, other)
    assert (job.state, job.attempts) == ("queued", 0)


# --- M02-11 1: the heartbeat with the smallest pool ------------------------------------------


async def lease_until(rig: Rig, job_id: UUID) -> datetime:
    found = await rig.rows("SELECT lease_until FROM jobs WHERE id = %s", job_id)
    assert isinstance(found[0][0], datetime)
    return found[0][0]


async def test_a_heartbeat_runs_while_the_batch_is_open_with_a_pool_of_four(
    engine_url: str,
) -> None:
    """A fetch that waits until a heartbeat has moved ``lease_until`` while the batch transaction
    is open; the batch commits and the job ends ``succeeded``, with no pool time-out.
    Mutation: the handler locks or updates its own ``jobs`` row inside the batch (it would block
    the heartbeat; here: the heartbeat could not get a connection)."""
    async with make_rig(engine_url, pool_max=4) as small:
        small.add("a", b"one", "g")
        ticks: asyncio.Queue[None] = asyncio.Queue()
        moved: list[bool] = []
        job_ref: list[UUID] = []

        async def sleep(_seconds: float) -> None:  # the heartbeat's wait: one beat per tick
            await ticks.get()

        async def in_the_batch(_ext: str) -> None:
            before = await lease_until(small, job_ref[0])
            ticks.put_nowait(None)
            async with asyncio.timeout(10):
                while await lease_until(small, job_ref[0]) <= before:
                    await asyncio.sleep(0.02)
            moved.append(True)

        small.connector.hooks["fetch"] = in_the_batch
        job_id = await enqueue(small, "sync", "sync:one")
        job_ref.append(job_id)
        async with working(small, sleep=sleep, heartbeat_seconds=5, lease_seconds=30):
            job = await wait_for(small, job_id, ("succeeded",), seconds=20)
        assert moved == [True]
        assert job.state == "succeeded"
        assert (await small.asset("a"))[2] is False
        assert await small.checkpoint() == "1"


# --- M02-11 2: no checkpoint row, then a sync ------------------------------------------------


async def test_a_reconcile_on_a_source_with_no_checkpoint_leaves_the_first_sync_a_full_start(
    rig: Rig,
) -> None:
    """Mutation: the lock row is inserted with an empty checkpoint value (the sync would pass
    ``Checkpoint('')`` and the connector would see a checkpoint that was never saved)."""
    rig.add("a", b"one", "g")
    assert await rig.rows("SELECT 1 FROM sync_checkpoints") == []
    await rig.reconcile()
    assert await rig.checkpoint() is None
    await rig.sync()
    assert rig.connector.checkpoints == [None]
    assert await rig.checkpoint() == "1"


# --- M02-11 2: two syncs of one source -------------------------------------------------------


async def ungranted_locks(rig: Rig) -> int:
    return int((await rig.rows("SELECT count(*) FROM pg_locks WHERE NOT granted"))[0][0])


async def test_a_second_sync_waits_for_the_checkpoint_and_reads_the_committed_one(
    rig: Rig,
) -> None:
    """The first sync holds the checkpoint row inside its batch (paused in ``changes``); the
    second blocks on that row (an ungranted lock in ``pg_locks``) and, once the first commits,
    receives the committed checkpoint, so nothing is processed twice: no failed item, no
    ``error`` evidence, a catalog equal to one sync. Mutation: drop ``FOR UPDATE`` (the second
    sync does not wait, so the lock is never seen, and it would read the old checkpoint)."""
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()  # the checkpoint row exists now, as it does for every source after one run
    before = await rig.checkpoint()
    rig.backend.change("a", b"one again")
    rig.add("c", b"three", "g")
    pause = Pause()
    rig.connector.hooks["changes"] = pause
    first = asyncio.create_task(rig.sync())
    await asyncio.wait_for(pause.reached.wait(), 10)
    second = asyncio.create_task(rig.sync())
    try:
        async with asyncio.timeout(10):
            while await ungranted_locks(rig) == 0:
                await asyncio.sleep(0.02)
        assert not second.done()
    finally:
        pause.release()
    await asyncio.wait_for(asyncio.gather(first, second), 20)
    after = await rig.checkpoint()
    assert after != before
    assert rig.connector.checkpoints == [None, before, after]  # the second saw the committed one
    assert [run[1] for run in await rig.runs()] == ["succeeded"] * 3
    for ext in ("a", "b", "c"):
        assert (await rig.current_evidence(ext))[0] == "known"
        assert not [row for row in await rig.revisions(ext) if row[1] == "failed"]
    assert len(await rig.changes("a")) == 2  # added, changed: once each
    assert len(await rig.changes("c")) == 1
    assert (await rig.rows("SELECT count(*) FROM assets"))[0][0] == 3


# --- M02-9 4 and M02-10 10: the pool rule ----------------------------------------------------


def settings(**values: Any) -> Settings:
    return Settings.model_validate(values)


def test_a_pool_of_one_connection_is_refused_by_name() -> None:
    with pytest.raises(PoolTooSmall, match="BRAIN_DATABASE_POOL_MAX"):
        engine.check_pool(settings(database_pool_max=1))


def test_more_handlers_than_half_the_pool_is_refused_by_name() -> None:
    """Mutation: ignore the bound (``check_pool`` returns whatever was asked)."""
    with pytest.raises(PoolTooSmall, match="BRAIN_WORKER_CONCURRENCY"):
        engine.check_pool(settings(database_pool_max=4, worker_concurrency=2))
    with pytest.raises(PoolTooSmall, match="BRAIN_WORKER_CONCURRENCY"):
        engine.check_pool(settings(database_pool_max=5, worker_concurrency=2))
    with pytest.raises(PoolTooSmall, match="BRAIN_WORKER_CONCURRENCY"):
        engine.check_pool(settings(database_pool_max=10, worker_concurrency=5))


@pytest.mark.parametrize("pool_max", [2, 3])
def test_a_pool_under_four_is_refused_by_its_own_name(pool_max: int) -> None:
    """Mutation: the extra runner is not counted for the pool."""
    with pytest.raises(PoolTooSmall, match="BRAIN_DATABASE_POOL_MAX"):
        engine.check_pool(settings(database_pool_max=pool_max))


def test_the_pool_rule_allows_half_the_pool_and_a_pool_of_four() -> None:
    assert engine.check_pool(settings(database_pool_max=4, worker_concurrency=1)) == 1
    assert engine.check_pool(settings(database_pool_max=10, worker_concurrency=4)) == 4
    assert engine.check_pool(settings(database_pool_max=10)) == 1  # the default concurrency


async def test_the_worker_and_the_service_refuse_to_start_on_a_small_pool(
    engine_url: str,
) -> None:
    async with make_rig(engine_url, pool_max=4, worker_concurrency=2) as bad:
        for start in (engine.run_worker, engine.serve):
            with pytest.raises(PoolTooSmall):
                await asyncio.wait_for(start(bad.env, asyncio.Event()), 5)
    async with make_rig(engine_url, pool_max=1) as bad:
        with pytest.raises(PoolTooSmall):
            await asyncio.wait_for(engine.run_worker(bad.env, asyncio.Event()), 5)


async def test_a_pool_of_four_completes_a_sync_of_several_items_and_two_syncs_in_turn(
    engine_url: str,
) -> None:
    """With ``BRAIN_DATABASE_POOL_MAX=4`` one sync of several items with content completes, and
    two syncs queued together both complete through the worker (one handler at a time; the
    second waits for the first, no time-out)."""
    async with make_rig(engine_url, pool_max=4) as small:
        for index in range(6):
            small.add(f"i{index}", f"content {index}".encode(), "g")
        first = await enqueue(small, "sync", "sync:first")
        second = await enqueue(small, "sync", "sync:second")
        async with working(small):
            await wait_for(small, first, ("succeeded",), seconds=20)
            await wait_for(small, second, ("succeeded",), seconds=20)
        assert [run[1] for run in await small.runs()] == ["succeeded", "succeeded"]
        assert (await small.rows("SELECT count(*) FROM assets"))[0][0] == 6
        assert (await small.rows("SELECT count(*) FROM content_objects"))[0][0] == 6


# --- criterion 3 with the worker: the scheduler and the worker together ----------------------


async def test_serve_runs_what_the_scheduler_enqueues(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    stop = asyncio.Event()
    task = asyncio.create_task(engine.serve(rig.env, stop))
    try:
        async with asyncio.timeout(30):
            while len([run for run in await rig.runs() if run[1] == "succeeded"]) < 2:
                await asyncio.sleep(0.05)
    finally:
        stop.set()
        await task
    assert {run[0] for run in await rig.runs()} == {"backfill", "reconcile"}
    assert (await rig.asset("a"))[2] is False
