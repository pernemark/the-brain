"""What the worker does with each ``BaseException`` a handler raises (M04-11 criteria 9, 10).

Real PostgreSQL; an injected clock and heartbeat ticker; no sleeps. Each case has a second job that
must still complete where the runner goes on. The exit cases run their own event loop in a
synchronous test and check the raised object's identity and the job's row. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.core import engine_reasons, jobs, worker
from brain.core.jobs import Job
from tests.core.jobs_support import LEAK, T0, AConn, FakeClock, Ticker
from tests.core.test_worker import assert_nothing_leaked

pytestmark = pytest.mark.anyio
WAIT = 20.0
Pool = AsyncConnectionPool[psycopg.AsyncConnection[Any]]


class Group(BaseExceptionGroup):
    pass


class Custom(BaseException):
    pass


class Rig:
    def __init__(self, pool: Pool, conn: AConn) -> None:
        self.pool, self.conn = pool, conn
        self.clock = FakeClock()
        self.stop = asyncio.Event()
        self.ticker = Ticker()

    async def add(self, kind: str, days: int = 1, **kw: Any) -> UUID:
        """A due job; the one with the larger ``days`` is leased first."""
        return await jobs.enqueue(
            self.conn,
            kind,
            kw.pop("payload", {}),
            f"key-{uuid4()}",
            T0 - timedelta(days),
            clock=self.clock,
            **kw,
        )

    async def row(self, job_id: UUID) -> Job:
        found = await jobs.get(self.conn, job_id)
        assert found is not None
        return found

    def run(self, handlers: dict[str, Any], **kw: Any) -> Any:
        kw.setdefault("poll_seconds", 60.0)
        kw.setdefault("lease_seconds", 30.0)
        kw.setdefault("sleep", self.ticker)
        kw.setdefault("clock", self.clock)
        return worker.run(self.pool.connection, handlers, self.stop, **kw)


@pytest.fixture
def rg(pool: Pool, jconn: AConn) -> Rig:
    return Rig(pool, jconn)


def raiser(error: BaseException) -> Any:
    async def handler(job: Job) -> None:
        raise error

    return handler


def named(name: str, base: type[BaseException] = Exception) -> type[BaseException]:
    return type(name, (base,), {})


# ---- criterion 10: the runner goes on ---------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "recorded"),
    [
        (lambda: ValueError(LEAK), "ValueError"),
        (lambda: ExceptionGroup(LEAK, [ValueError(LEAK)]), "ExceptionGroup"),
        (lambda: Custom(LEAK), "Custom"),
        (lambda: GeneratorExit(LEAK), "GeneratorExit"),
        (lambda: BaseExceptionGroup(LEAK, [Custom(LEAK)]), "BaseExceptionGroup"),
        (lambda: Group(LEAK, [Custom(LEAK)]), "Group"),
        (lambda: asyncio.CancelledError(), "CancelledError"),
    ],
)
async def test_these_failures_fail_the_job_by_class_name_and_the_runner_goes_on(
    rg: Rig, caplog: pytest.LogCaptureFixture, make: Any, recorded: str
) -> None:
    caplog.set_level(logging.DEBUG)
    error = make()
    error.add_note(LEAK)

    async def after(job: Job) -> None:
        rg.stop.set()

    bad = await rg.add("bad", 3)
    good = await rg.add("good", payload={})
    await asyncio.wait_for(rg.run({"bad": raiser(error), "good": after}), WAIT)
    failed = await rg.row(bad)
    assert (failed.state, failed.last_error) == ("failed", recorded)
    assert (await rg.row(good)).state == "succeeded"
    assert_nothing_leaked(caplog, LEAK)


async def test_a_handler_that_raises_the_bare_cancelled_error_is_its_own_failure(
    rg: Rig,
) -> None:
    """Amendment M02-11 2: "cancellation does not call fail" is the runner's own cancellation."""

    async def after(job: Job) -> None:
        rg.stop.set()

    bad = await rg.add("bad", 3)
    await rg.add("good")
    await asyncio.wait_for(rg.run({"bad": raiser(asyncio.CancelledError()), "good": after}), WAIT)
    assert (await rg.row(bad)).last_error == "CancelledError"


# ---- criterion 10: a group holding an exit leaves the worker ----------------------------------


def run_loop(coro: Any) -> BaseException:
    """Run ``coro`` in an event loop of its own and return what it raised."""
    try:
        asyncio.run(coro)
    except BaseException as error:
        return error
    raise AssertionError("nothing was raised")


async def _exit_case(pool: Pool, conn: AConn, error: BaseException, kinds: int) -> tuple[Job, Any]:
    rg = Rig(pool, conn)
    bad = await rg.add("bad", 3)
    second = [await rg.add("slow", 2) for _ in range(kinds - 1)]
    started = asyncio.Event()
    cancelled: list[bool] = []

    async def slow(job: Job) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def bad_handler(job: Job) -> None:
        if second:
            await started.wait()
        raise error

    try:
        await asyncio.wait_for(rg.run({"bad": bad_handler, "slow": slow}, concurrency=kinds), WAIT)
    finally:
        assert cancelled == [True] * (kinds - 1)  # the other runners were cancelled and awaited
        row = await rg.row(bad)
        for other in second:
            assert (await rg.row(other)).state == "running"
    return row, rg


def _exit_in_own_loop(error: BaseException, url: str, kinds: int) -> tuple[BaseException, Any]:
    holder: list[Any] = []

    async def main() -> None:
        async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
            pool: Pool = AsyncConnectionPool(
                url, kwargs={"autocommit": True}, min_size=1, max_size=8, open=False
            )
            await pool.open(wait=True)
            try:
                row, _ = await _exit_case(pool, conn, error, kinds)
                holder.append(row)
            finally:
                await pool.close()

    raised = run_loop(main())
    return raised, holder


@pytest.mark.parametrize("concurrency", [1, 2])
@pytest.mark.parametrize(
    "make",
    [
        lambda: BaseExceptionGroup(LEAK, [KeyboardInterrupt()]),
        lambda: BaseExceptionGroup(LEAK, [ValueError(LEAK), SystemExit(3)]),
        lambda: BaseExceptionGroup("a", [BaseExceptionGroup("b", [KeyboardInterrupt()])]),
        lambda: Group(LEAK, [SystemExit()]),
    ],
)
def test_a_group_holding_an_exit_records_nothing_and_leaves_the_worker(
    migrated_database_url: str, make: Any, concurrency: int
) -> None:
    error = make()
    with psycopg.connect(migrated_database_url, autocommit=True) as plain:
        plain.execute("TRUNCATE jobs")
    raised, _ = _exit_in_own_loop(error, migrated_database_url, concurrency)
    assert raised is error  # the same object, not a wrapping group
    with psycopg.connect(migrated_database_url, autocommit=True) as plain:
        rows = plain.execute("SELECT kind, state, last_error FROM jobs ORDER BY kind").fetchall()
    assert ("bad", "running", None) in rows


@pytest.mark.parametrize("error", [KeyboardInterrupt(), SystemExit(2)])
def test_a_bare_exit_records_nothing_and_leaves_the_worker(
    migrated_database_url: str, error: Any
) -> None:
    with psycopg.connect(migrated_database_url, autocommit=True) as plain:
        plain.execute("TRUNCATE jobs")
    raised, _ = _exit_in_own_loop(error, migrated_database_url, 1)
    assert raised is error
    with psycopg.connect(migrated_database_url, autocommit=True) as plain:
        rows = plain.execute("SELECT state, last_error FROM jobs").fetchall()
    assert rows == [("running", None)]


# ---- criterion 10: while the runner is being cancelled ----------------------------------------


@pytest.mark.parametrize("make", [lambda: Custom(LEAK), lambda: ValueError(LEAK)])
async def test_a_failure_while_the_runner_is_cancelled_records_nothing(rg: Rig, make: Any) -> None:
    started = asyncio.Event()

    async def stubborn(job: Job) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise make() from None

    job_id = await rg.add("bad", 3)
    task = asyncio.create_task(rg.run({"bad": stubborn}))
    await asyncio.wait_for(started.wait(), WAIT)
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=WAIT)
    assert done
    assert task.cancelled()
    row = await rg.row(job_id)
    assert (row.state, row.last_error) == ("running", None)


# ---- criterion 9: one rule for class names ----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Good_name1", "Good_name1"), ("Bad name!", "Exception"), ("É" + "x", "Exception"),
     ("E" * 100, "E" * 100), ("E" * 101, "Exception"), ("1abc", "Exception")],
)  # fmt: skip
def test_failure_text_uses_the_class_name_rule_of_the_guards(name: str, expected: str) -> None:
    assert worker.failure_text(named(name)("x")) == expected


def test_failure_text_and_the_engine_share_one_implementation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.core import engine_counts

    error = named("Fine")("x")
    assert worker.failure_text(error) == "Fine"
    monkeypatch.setattr(engine_reasons, "is_class_name", lambda name: False)
    assert worker.failure_text(error) == "Exception"
    assert engine_counts.class_name(error) == "Exception"
    assert engine_reasons.reason_of(error) == "ConnectorError"


async def test_an_unknown_kind_fails_with_no_handler_and_no_payload_or_key_leaks(
    rg: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    async def known(job: Job) -> None:
        rg.stop.set()

    mystery = await rg.add("mystery", 3, payload={"secret": LEAK}, max_attempts=1)
    await rg.conn.execute(
        "UPDATE jobs SET idempotency_key = %s WHERE id = %s", (f"key-{LEAK}", mystery)
    )
    await rg.add("known")
    await asyncio.wait_for(rg.run({"known": known}), WAIT)
    dead = await rg.row(mystery)
    assert (dead.state, dead.last_error) == ("dead", "no handler")
    assert_nothing_leaked(caplog, LEAK)
