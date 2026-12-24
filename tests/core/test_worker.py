"""``brain.core.worker`` on real PostgreSQL: dispatch, failures, stop, cancellation and restart.

The queue's time comes from an injected ``FakeClock`` and the heartbeat's waits from a ``Ticker``;
the tests wait for events, not for time (M02-4 criteria 8 to 10, M02-10 amendments 1, 3 and 4).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.core import jobs, worker
from brain.core.catalog import assets, sources
from brain.core.catalog.assets import Change
from brain.core.connector_api import ConnectorError
from brain.core.job_types import InvalidJob
from brain.core.jobs import Job
from brain.core.log import JsonFormatter
from tests.core.jobs_support import LEAK, T0, AConn, FakeClock, Ticker, scalar, snapshot

pytestmark = pytest.mark.anyio
Handler = Callable[[Job], Awaitable[None]]
Pool = AsyncConnectionPool[psycopg.AsyncConnection[Any]]
WAIT = 20.0


class Harness:
    """Starts workers on the pool with the test clock and a heartbeat ticker, and stops them all."""

    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.clock = FakeClock()
        self.stop = asyncio.Event()
        self.ticker = Ticker()
        self.tasks: list[asyncio.Task[None]] = []

    def start(self, handlers: dict[str, Handler], **kw: Any) -> asyncio.Task[None]:
        kw.setdefault("poll_seconds", 60.0)
        kw.setdefault("lease_seconds", 30.0)
        kw.setdefault("sleep", self.ticker)
        kw.setdefault("clock", self.clock)
        connect = kw.pop("connect", self.pool.connection)
        stop = kw.pop("stop", self.stop)
        task = asyncio.create_task(worker.run(connect, handlers, stop, **kw))
        self.tasks.append(task)
        return task

    async def finish(self, task: asyncio.Task[None]) -> None:
        """Wait for a worker whose handler sets the stop event."""
        await asyncio.wait_for(task, WAIT)


@pytest.fixture
async def h(pool: Pool) -> AsyncIterator[Harness]:
    harness = Harness(pool)
    yield harness
    for task in harness.tasks:
        task.cancel()
    if harness.tasks:  # bounded, so a worker that ignores cancellation fails the test, not the run
        await asyncio.wait(harness.tasks, timeout=WAIT)


async def add(conn: AConn, clock: FakeClock, kind: str, key: str | None = None, **kw: Any) -> UUID:
    run_after = kw.pop("run_after", None)
    payload = kw.pop("payload", {})
    return await jobs.enqueue(
        conn, kind, payload, key or f"key-{uuid4()}", run_after, clock=clock, **kw
    )


async def cancel(task: asyncio.Task[None]) -> None:
    """Cancel a worker and require that it ends cancelled (CancelledError is never swallowed)."""
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=WAIT)
    assert done, "the worker did not stop when it was cancelled"
    assert task.cancelled()
    with pytest.raises(asyncio.CancelledError):
        await task


async def row(conn: AConn, job_id: UUID) -> Job:
    job = await jobs.get(conn, job_id)
    assert job is not None
    return job


def assert_nothing_leaked(caplog: pytest.LogCaptureFixture, *canaries: str) -> None:
    assert caplog.records
    for record in caplog.records:
        assert record.exc_info is None, "an exception was logged with its traceback"
        assert record.exc_text is None
        text = json.dumps(record.__dict__, default=str) + JsonFormatter().format(record)
        for canary in canaries:
            assert canary not in text


# ---- criterion 8: dispatch, stop, unknown kind ------------------------------------------------


async def test_jobs_are_dispatched_by_kind_and_completed(h: Harness, jconn: AConn) -> None:
    seen: list[tuple[str, UUID, dict[str, Any]]] = []

    async def alpha(job: Job) -> None:
        seen.append(("alpha", job.id, job.payload))

    async def beta(job: Job) -> None:
        seen.append(("beta", job.id, job.payload))
        h.stop.set()

    first = await add(
        jconn, h.clock, "alpha", payload={"n": 1}, run_after=T0 - timedelta(minutes=2)
    )
    second = await add(
        jconn, h.clock, "beta", payload={"n": 2}, run_after=T0 - timedelta(minutes=1)
    )
    await h.finish(h.start({"alpha": alpha, "beta": beta}))
    assert seen == [("alpha", first, {"n": 1}), ("beta", second, {"n": 2})]
    for job_id in (first, second):
        job = await row(jconn, job_id)
        assert (job.state, job.attempts, job.lease_owner, job.last_error) == (
            "succeeded",
            1,
            None,
            None,
        )


async def test_the_worker_leases_with_its_id_and_the_injected_clock(
    h: Harness, jconn: AConn
) -> None:
    during: list[Job] = []

    async def handler(job: Job) -> None:
        during.append(await row(jconn, job.id))
        h.stop.set()

    await add(jconn, h.clock, "k")
    await h.finish(h.start({"k": handler}, worker_id="node-a", lease_seconds=45))
    assert during[0].state == "running"
    assert during[0].lease_owner == "node-a-0"
    assert during[0].lease_until == T0 + timedelta(seconds=45)


async def test_stop_before_start_leases_nothing(h: Harness, jconn: AConn) -> None:
    job_id = await add(jconn, h.clock, "k")
    h.stop.set()
    await h.finish(h.start({"k": _never}))
    assert (await row(jconn, job_id)).state == "queued"


async def _never(job: Job) -> None:
    raise AssertionError("no job should run")


async def test_stop_wakes_an_idle_worker_at_once(h: Harness, pool: Pool) -> None:
    asked = asyncio.Event()

    class Watching:
        def __call__(self) -> Any:
            asked.set()
            return pool.connection()

    task = h.start({"k": _never}, connect=Watching(), poll_seconds=3600)
    await asyncio.wait_for(asked.wait(), WAIT)
    h.stop.set()
    await h.finish(task)  # an idle wait of an hour was cut short by the event
    assert task.done()
    assert task.exception() is None


async def test_stop_lets_the_running_job_finish_and_leases_no_more(
    h: Harness, jconn: AConn
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(job: Job) -> None:
        started.set()
        await release.wait()

    first = await add(jconn, h.clock, "k", run_after=T0 - timedelta(minutes=2))
    second = await add(jconn, h.clock, "k", run_after=T0 - timedelta(minutes=1))
    task = h.start({"k": handler})
    await asyncio.wait_for(started.wait(), WAIT)
    h.stop.set()
    await asyncio.sleep(0)
    assert not task.done()  # waits for the job in flight
    release.set()
    await h.finish(task)
    assert (await row(jconn, first)).state == "succeeded"
    assert (await row(jconn, second)).state == "queued"


async def test_a_kind_without_a_handler_fails_with_no_handler_and_the_worker_goes_on(
    h: Harness, jconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    done: list[UUID] = []

    async def known(job: Job) -> None:
        done.append(job.id)
        h.stop.set()

    mystery = await add(jconn, h.clock, "mystery", run_after=T0 - timedelta(minutes=1))
    good = await add(jconn, h.clock, "known")
    await h.finish(h.start({"known": known}))
    failed = await row(jconn, mystery)
    assert (failed.state, failed.last_error, failed.attempts) == ("failed", "no handler", 1)
    assert failed.run_after > h.clock.now  # retried later, like any failure
    assert failed.lease_owner is None
    assert done == [good]
    assert (await row(jconn, good)).state == "succeeded"


async def test_a_kind_without_a_handler_is_dead_after_its_last_attempt(
    h: Harness, jconn: AConn
) -> None:
    async def known(job: Job) -> None:
        h.stop.set()

    mystery = await add(
        jconn, h.clock, "mystery", max_attempts=1, run_after=T0 - timedelta(minutes=1)
    )
    await add(jconn, h.clock, "known")
    await h.finish(h.start({"known": known}))
    dead = await row(jconn, mystery)
    assert (dead.state, dead.last_error) == ("dead", "no handler")


async def test_kinds_limits_what_the_worker_leases(h: Harness, jconn: AConn) -> None:
    async def known(job: Job) -> None:
        h.stop.set()

    other = await add(jconn, h.clock, "other", run_after=T0 - timedelta(minutes=1))
    await add(jconn, h.clock, "known")
    await h.finish(h.start({"known": known}, kinds=["known"]))
    assert (await row(jconn, other)).state == "queued"


async def test_a_sync_handler_fails_the_job_not_the_worker(h: Harness, jconn: AConn) -> None:
    def not_async(job: Job) -> None:
        return None

    async def after(job: Job) -> None:
        h.stop.set()

    bad = await add(jconn, h.clock, "bad", run_after=T0 - timedelta(minutes=1))
    await add(jconn, h.clock, "after")
    await h.finish(h.start({"bad": not_async, "after": after}))  # type: ignore[dict-item]
    assert (await row(jconn, bad)).last_error == "TypeError"


# ---- M02-10 amendment 1: what a failure records and logs --------------------------------------


class _Hostile(Exception):
    def __str__(self) -> str:
        raise AssertionError("the exception's text must never be read")

    __repr__ = __str__


def _connector_error() -> Exception:
    return ConnectorError(LEAK)


def _runtime_error_with_context() -> Exception:
    try:
        raise ValueError(LEAK)
    except ValueError:
        return _raised(RuntimeError("fixed text"))


def _runtime_error_with_cause() -> Exception:
    try:
        raise RuntimeError("fixed text") from ValueError(LEAK)
    except RuntimeError as exc:
        return exc


def _raised(exc: Exception) -> Exception:
    try:
        raise exc  # keeps the active ValueError as its __context__
    except RuntimeError as caught:
        return caught


def _long_name() -> Exception:
    long_named: type[Exception] = type("E" * 5000, (Exception,), {})
    return long_named(LEAK)


@pytest.mark.parametrize(
    ("make", "recorded"),
    [
        (_connector_error, "ConnectorError"),
        (_runtime_error_with_context, "RuntimeError"),
        (_runtime_error_with_cause, "RuntimeError"),
        (_Hostile, "_Hostile"),
        (lambda: psycopg.OperationalError(f"{LEAK} host=db.internal"), "OperationalError"),
    ],
)
async def test_a_failed_job_records_the_class_name_and_no_exception_text(
    h: Harness,
    jconn: AConn,
    caplog: pytest.LogCaptureFixture,
    make: Callable[[], Exception],
    recorded: str,
) -> None:
    caplog.set_level(logging.DEBUG)

    async def boom(job: Job) -> None:
        raise make()

    async def after(job: Job) -> None:
        h.stop.set()

    bad = await add(jconn, h.clock, "boom", payload={"secret": LEAK}, run_after=T0 - timedelta(1))
    await add(jconn, h.clock, "after")
    await h.finish(h.start({"boom": boom, "after": after}))
    failed = await row(jconn, bad)
    assert failed.state == "failed"
    assert failed.last_error == recorded
    dump = json.dumps(await scalar(jconn, "SELECT to_jsonb(j) FROM jobs j WHERE id = %s", bad))
    assert LEAK in dump  # the payload is stored, as it must be ...
    assert LEAK not in (failed.last_error or "")  # ... but never copied into the error
    assert_nothing_leaked(caplog, LEAK, "fixed text", "db.internal")


async def test_a_class_name_over_the_guards_limit_is_recorded_as_exception(
    h: Harness, jconn: AConn
) -> None:
    async def boom(job: Job) -> None:
        h.stop.set()
        raise _long_name()

    bad = await add(jconn, h.clock, "boom")
    await h.finish(h.start({"boom": boom}))
    failed = await row(jconn, bad)
    assert (failed.state, failed.last_error) == ("failed", "Exception")  # M04-11 criterion 9


async def test_the_failure_is_logged_with_ids_and_the_class_name_only(
    h: Harness, jconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def boom(job: Job) -> None:
        h.stop.set()
        raise ConnectorError(LEAK)

    bad = await add(jconn, h.clock, "boom", payload={"secret": LEAK})
    await h.finish(h.start({"boom": boom}))
    failures = [r for r in caplog.records if r.getMessage() == "job failed"]
    assert len(failures) == 1
    fields = failures[0].fields  # type: ignore[attr-defined]
    assert fields == {
        "job_id": str(bad),
        "kind": "boom",
        "attempts": 1,
        "error_class": "ConnectorError",
    }
    assert_nothing_leaked(caplog, LEAK)


async def test_a_handler_that_raises_cancelled_error_itself_fails_the_job(
    h: Harness, jconn: AConn
) -> None:
    async def odd(job: Job) -> None:
        raise asyncio.CancelledError

    async def after(job: Job) -> None:
        h.stop.set()

    odd_id = await add(jconn, h.clock, "odd", run_after=T0 - timedelta(minutes=1))
    await add(jconn, h.clock, "after")
    task = h.start({"odd": odd, "after": after})
    await h.finish(task)  # the worker was not cancelled, so it went on to the next job
    assert not task.cancelled()
    assert (await row(jconn, odd_id)).last_error == "CancelledError"


async def test_the_database_going_away_is_survived_and_its_text_is_not_logged(
    h: Harness, pool: Pool, jconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    failures = [2]

    def flaky() -> Any:
        if failures[0] > 0:
            failures[0] -= 1
            raise psycopg.OperationalError(f"{LEAK} password=hunter2")
        return pool.connection()

    async def ok(job: Job) -> None:
        h.stop.set()

    job_id = await add(jconn, h.clock, "k")
    await h.finish(h.start({"k": ok}, connect=flaky, poll_seconds=0.01))
    assert (await row(jconn, job_id)).state == "succeeded"
    assert any(r.getMessage() == "lease failed" for r in caplog.records)
    assert_nothing_leaked(caplog, LEAK, "hunter2")


async def test_a_pool_without_autocommit_commits_every_queue_call(
    h: Harness, jconn: AConn, jobs_url: str
) -> None:
    """The service's pool (``Database.connection``) commits when the connection is returned."""
    async with AsyncConnectionPool(jobs_url, min_size=1, max_size=4, open=False) as manual:

        async def ok(job: Job) -> None:
            h.stop.set()

        job_id = await add(jconn, h.clock, "k")
        await h.finish(h.start({"k": ok}, connect=manual.connection))
    done = await row(jconn, job_id)  # read through another connection: it was committed
    assert (done.state, done.attempts, done.lease_owner) == ("succeeded", 1, None)


# ---- criterion 9, M02-10 amendment 4: cancellation and restart --------------------------------


async def test_cancelling_a_worker_re_raises_and_leaves_the_job_to_lease_expiry(
    h: Harness, jconn: AConn
) -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(job: Job) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    job_id = await add(jconn, h.clock, "k")
    task = h.start({"k": handler}, worker_id="w1")
    await asyncio.wait_for(started.wait(), WAIT)
    await cancel(task)
    assert task.cancelled()  # not swallowed
    assert cancelled.is_set()  # the handler was cancelled and awaited before run returned
    left = await row(jconn, job_id)
    assert (left.state, left.lease_owner, left.attempts, left.last_error) == (
        "running",
        "w1-0",
        1,
        None,
    )  # not failed: no text recorded for a cancellation
    assert await scalar(jconn, "SELECT count(*) FROM jobs WHERE state <> 'running'") == 0
    assert await jobs.lease(jconn, "w2", None, 30, clock=h.clock) is None  # lease still holds
    h.clock.advance(30)
    again = await jobs.lease(jconn, "w2", None, 30, clock=h.clock)
    assert again is not None
    assert (again.id, again.attempts) == (job_id, 2)


async def test_cancelling_an_idle_worker_re_raises(h: Harness, pool: Pool) -> None:
    asked = asyncio.Event()

    def watching() -> Any:
        asked.set()
        return pool.connection()

    task = h.start({"k": _never}, connect=watching)
    await asyncio.wait_for(asked.wait(), WAIT)
    await cancel(task)
    assert task.cancelled()


async def test_a_worker_killed_mid_job_restarts_and_the_job_finishes_once(
    h: Harness, pool: Pool, jconn: AConn
) -> None:
    source = await sources.upsert(jconn, name=f"src-{uuid4()}", connector_type="fake")
    effects: list[tuple[bool, str | None]] = []
    first_applied, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(job: Job) -> None:
        change = Change(
            source_id=source.id,
            external_id="doc-1",
            kind="added",
            change_key=f"job-{job.id}",
            path="docs/a.md",
        )
        async with pool.connection() as conn:
            result = await assets.apply_change(conn, change)
        effects.append((result.applied, result.kind))
        if job.attempts == 1:  # the first worker dies after its side effect, before completing
            first_applied.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        h.stop.set()  # the second worker's run: stop after this job

    job_id = await add(jconn, h.clock, "sync")
    first = h.start({"sync": handler}, worker_id="w1")
    await asyncio.wait_for(first_applied.wait(), WAIT)
    await cancel(first)
    assert cancelled.is_set()
    assert (await row(jconn, job_id)).state == "running"
    h.clock.advance(31)
    await h.finish(h.start({"sync": handler}, worker_id="w2"))
    done = await row(jconn, job_id)
    assert (done.state, done.attempts, done.last_error) == ("succeeded", 2, None)
    assert effects == [(True, "added"), (False, "added")]  # replayed key: a no-op, not an error
    key = f"job-{job_id}"
    assert await scalar(jconn, "SELECT count(*) FROM asset_changes WHERE change_key = %s", key) == 1
    assert await scalar(jconn, "SELECT count(*) FROM assets WHERE source_id = %s", source.id) == 1


async def test_a_replayed_or_ignored_change_is_a_no_op_not_a_job_failure(
    h: Harness, pool: Pool, jconn: AConn
) -> None:
    source = await sources.upsert(jconn, name=f"src-{uuid4()}", connector_type="fake")
    async with pool.connection() as conn:
        await assets.apply_change(
            conn, Change(source.id, "gone", "deleted", "del-1", path="docs/gone.md")
        )
    results: list[tuple[bool, str | None]] = []

    async def handler(job: Job) -> None:
        async with pool.connection() as conn:
            applied = await assets.apply_change(
                conn, Change(**job.payload["change"] | {"source_id": source.id})
            )
        results.append((applied.applied, applied.kind))
        if len(results) == 4:
            h.stop.set()

    ignored = {
        "external_id": "gone",
        "kind": "changed",
        "change_key": "ign-1",
        "path": "docs/gone.md",
    }
    added = {"external_id": "new", "kind": "added", "change_key": "add-1", "path": "docs/new.md"}
    ids = [
        await add(
            jconn, h.clock, "apply", payload={"change": change}, run_after=T0 - timedelta(minutes=m)
        )
        for change, m in ((ignored, 9), (ignored, 8), (added, 7), (added, 6))
    ]
    await h.finish(h.start({"apply": handler}))
    assert results == [(False, "ignored"), (False, "ignored"), (True, "added"), (False, "added")]
    for job_id in ids:
        job = await row(jconn, job_id)
        assert (job.state, job.attempts, job.last_error) == ("succeeded", 1, None)


# ---- the heartbeat ----------------------------------------------------------------------------


async def test_the_heartbeat_keeps_the_lease_of_a_long_job(h: Harness, jconn: AConn) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(job: Job) -> None:
        started.set()
        await release.wait()

    job_id = await add(jconn, h.clock, "k")
    task = h.start({"k": slow}, worker_id="w1", lease_seconds=30, heartbeat_seconds=10)
    await asyncio.wait_for(started.wait(), WAIT)
    await h.ticker.waits(1)
    assert h.ticker.requested == [10]
    h.clock.advance(25)
    h.ticker.tick()
    await h.ticker.waits(2)  # the first beat has been written
    assert (await row(jconn, job_id)).lease_until == h.clock.now + timedelta(seconds=30)
    h.clock.advance(15)  # past the first expiry (30 s), inside the extended one (55 s)
    assert await jobs.lease(jconn, "w2", None, 30, clock=h.clock) is None
    h.stop.set()
    release.set()
    await h.finish(task)
    assert (await row(jconn, job_id)).state == "succeeded"


async def test_a_lost_lease_cancels_the_handler_and_records_nothing(
    h: Harness, jconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow(job: Job) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    job_id = await add(jconn, h.clock, "k")
    task = h.start({"k": slow}, worker_id="w1", lease_seconds=30, heartbeat_seconds=10)
    await asyncio.wait_for(started.wait(), WAIT)
    await h.ticker.waits(1)
    h.clock.advance(31)  # the lease ran out before the beat
    h.ticker.tick()
    await asyncio.wait_for(cancelled.wait(), WAIT)
    h.stop.set()
    await h.finish(task)
    lost = await row(jconn, job_id)
    assert (lost.state, lost.lease_owner, lost.attempts, lost.last_error) == (
        "running",
        "w1-0",
        1,
        None,
    )  # neither completed nor failed: it belongs to whoever leases it next
    messages = {r.getMessage() for r in caplog.records}
    assert "lease lost" in messages
    # no attempt to record an outcome for a job that is no longer this worker's
    assert not messages & {"job succeeded", "job failed", "lease lost before the job was recorded"}
    taken = await jobs.lease(jconn, "w2", None, 30, clock=h.clock)
    assert taken is not None
    assert taken.attempts == 2


async def test_a_job_finished_after_its_lease_expired_is_not_recorded_over_the_new_holder(
    h: Harness, jconn: AConn
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(job: Job) -> None:
        started.set()
        await release.wait()

    job_id = await add(jconn, h.clock, "k")
    task = h.start({"k": slow}, worker_id="w1", lease_seconds=30)
    await asyncio.wait_for(started.wait(), WAIT)
    h.clock.advance(31)
    taken = await jobs.lease(jconn, "w2", None, 30, clock=h.clock)  # another worker took over
    assert taken is not None
    h.stop.set()
    release.set()  # the first handler now finishes, with no heartbeat in between
    await h.finish(task)
    now = await row(jconn, job_id)
    assert (now.state, now.lease_owner, now.attempts) == ("running", "w2", 2)  # w1's complete lost


# ---- M02-10 amendment 3: concurrency ----------------------------------------------------------


@pytest.mark.parametrize("bad", [0, -1, True, 1.0, "2", None])
async def test_concurrency_must_be_an_integer_of_at_least_one(
    h: Harness, jconn: AConn, bad: Any
) -> None:
    job_id = await add(jconn, h.clock, "k")
    with pytest.raises(ValueError, match="concurrency"):
        await worker.run(h.pool.connection, {"k": _never}, h.stop, concurrency=bad, clock=h.clock)
    assert (await row(jconn, job_id)).state == "queued"


@pytest.mark.parametrize(
    "kw",
    [
        {"lease_seconds": 0},
        {"lease_seconds": float("nan")},
        {"heartbeat_seconds": 0},
        {"heartbeat_seconds": 30, "lease_seconds": 30},
        {"poll_seconds": 0},
        {"poll_seconds": float("inf")},
    ],
)
async def test_bad_timings_are_refused(h: Harness, kw: dict[str, Any]) -> None:
    with pytest.raises(InvalidJob):
        await worker.run(h.pool.connection, {}, h.stop, clock=h.clock, **kw)


@pytest.mark.parametrize("concurrency", [1, 2, 4])
async def test_no_more_handlers_run_at_once_than_concurrency_allows(
    h: Harness, jconn: AConn, concurrency: int
) -> None:
    active, peak, finished = 0, 0, 0
    full = asyncio.Event()  # set once ``concurrency`` handlers are inside together
    # The runners queue for the turn in the order they start and there are jobs for all of them,
    # so every runner there is leases one: a runner too many is a lease owner too many, however
    # busy the machine is. No wait for a time decides the test.
    owners: set[str | None] = set()

    async def handler(job: Job) -> None:
        nonlocal active, peak, finished
        owners.add(job.lease_owner)
        active += 1
        peak = max(peak, active)
        if active == concurrency:
            full.set()
        await full.wait()  # however slowly the runners lease, none leaves before the last is in
        active -= 1
        finished += 1
        if finished == 8:
            h.stop.set()

    for n in range(8):
        await add(jconn, h.clock, "k", run_after=T0 - timedelta(minutes=n + 1))
    await h.finish(h.start({"k": handler}, concurrency=concurrency, worker_id="node"))
    assert owners == {f"node-{n}" for n in range(concurrency)}
    assert peak == concurrency
    assert await scalar(jconn, "SELECT count(*) FROM jobs WHERE state = 'succeeded'") == 8


async def test_handlers_really_run_at_the_same_time(h: Harness, jconn: AConn) -> None:
    barrier = asyncio.Barrier(3)  # opens only when three handlers are inside at once
    finished = 0

    async def handler(job: Job) -> None:
        nonlocal finished
        await barrier.wait()
        finished += 1
        if finished == 3:
            h.stop.set()

    for _ in range(3):
        await add(jconn, h.clock, "k")
    await h.finish(h.start({"k": handler}, concurrency=3))
    assert (
        await scalar(
            jconn, "SELECT count(DISTINCT lease_owner) FROM jobs WHERE state = 'succeeded'"
        )
        == 0
    )


async def test_every_runner_has_its_own_lease_owner(h: Harness, jconn: AConn) -> None:
    barrier = asyncio.Barrier(3)
    owners: list[str | None] = []

    async def handler(job: Job) -> None:
        await barrier.wait()
        owners.append((await row(jconn, job.id)).lease_owner)
        if len(owners) == 3:
            h.stop.set()

    for _ in range(3):
        await add(jconn, h.clock, "k")
    await h.finish(h.start({"k": handler}, concurrency=3, worker_id="node"))
    assert sorted(o for o in owners if o) == ["node-0", "node-1", "node-2"]


async def test_a_runner_waiting_for_its_turn_when_the_stop_comes_leases_nothing(
    h: Harness, jconn: AConn
) -> None:
    first = await add(jconn, h.clock, "k", run_after=T0 - timedelta(minutes=2))
    second = await add(jconn, h.clock, "k", run_after=T0 - timedelta(minutes=1))
    untouched = await snapshot(jconn, second)
    asked = 0

    @asynccontextmanager
    async def connect() -> AsyncIterator[AConn]:
        nonlocal asked
        asked += 1
        leasing = asked == 1  # the first runner's lease: it holds the turn here
        async with h.pool.connection() as conn:
            yield conn
        if leasing:
            await asyncio.sleep(0)  # the other runner has started and waits for the turn
            h.stop.set()

    async def handler(job: Job) -> None:
        pass

    await h.finish(h.start({"k": handler}, concurrency=2, connect=connect))
    assert await snapshot(jconn, second) == untouched  # no lease, no attempt counted
    leased_before_the_stop = await row(jconn, first)
    assert (leased_before_the_stop.state, leased_before_the_stop.attempts) == ("succeeded", 1)


async def test_a_runner_waiting_for_a_connection_when_the_stop_comes_leases_nothing(
    h: Harness, jconn: AConn
) -> None:
    job_ids = [await add(jconn, h.clock, "k") for _ in range(2)]
    untouched = [await snapshot(jconn, job_id) for job_id in job_ids]

    @asynccontextmanager
    async def connect() -> AsyncIterator[AConn]:
        await asyncio.sleep(0)
        h.stop.set()  # the runner has its turn and no connection yet
        async with h.pool.connection() as conn:
            yield conn

    await h.finish(h.start({"k": _never}, concurrency=2, connect=connect))
    assert [await snapshot(jconn, job_id) for job_id in job_ids] == untouched


async def test_cancelling_a_concurrent_worker_cancels_every_handler(
    h: Harness, jconn: AConn
) -> None:
    inside, all_inside = 0, asyncio.Event()
    cancelled = 0

    async def handler(job: Job) -> None:
        nonlocal inside, cancelled
        inside += 1
        if inside == 3:
            all_inside.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled += 1
            raise

    for _ in range(3):
        await add(jconn, h.clock, "k")
    task = h.start({"k": handler}, concurrency=3)
    await asyncio.wait_for(all_inside.wait(), WAIT)
    await cancel(task)
    assert cancelled == 3
    assert task.cancelled()
