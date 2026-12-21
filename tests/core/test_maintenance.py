"""The maintenance loop (M12-9 criterion 13): ``run_once``, ``run`` and ``engine.serve``. Real
PostgreSQL. Synthetic data only; time is the injected clock and a test ``wait``, not sleeps.

Mutation: swallow ``CancelledError`` in the loop (the cancel tests hang and their timeout fails)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain.config import Settings
from brain.core import engine, maintenance
from brain.core.maintenance import MaintenanceResult
from tests.core.engine_support import Rig
from tests.core.maintenance_support import DAY, NOW, Db

pytestmark = pytest.mark.anyio
WAIT = 20.0


def connector(url: str, fail_first: int = 0) -> tuple[Callable[[], Any], list[int]]:
    calls: list[int] = []

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        calls.append(1)
        if len(calls) <= fail_first:
            raise psycopg.OperationalError("the database is away: CANARY-LOOP")
        async with await psycopg.AsyncConnection.connect(url) as conn:
            yield conn

    return connect, calls


async def seed(db: Db) -> None:
    await db.run(key="sync:gone", attempt=1, started_at=NOW - timedelta(hours=3))
    await db.job("old", "succeeded", updated_at=NOW - 30 * DAY)


async def test_run_once_sweeps_then_purges_and_returns_exact_counts(mdb: Db) -> None:
    await seed(mdb)
    connect, _ = connector(mdb.url)
    result = await maintenance.run_once(connect, Settings(), lambda: NOW)
    assert result == MaintenanceResult(swept=1, purged=1)
    with pytest.raises(FrozenInstanceError):
        result.swept = 2  # type: ignore[misc]
    assert await mdb.keys() == set()
    assert await maintenance.run_once(connect, Settings(), lambda: NOW) == MaintenanceResult(0, 0)


async def test_an_injected_wait_drives_three_ticks(mdb: Db) -> None:
    connect, calls = connector(mdb.url)
    stop = asyncio.Event()
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            stop.set()

    await maintenance.run(connect, Settings(), stop, clock=lambda: NOW, wait=wait)
    assert len(calls) == 3
    assert waits == [300.0] * 3


async def test_a_failing_tick_is_logged_by_class_name_and_the_next_one_succeeds(
    mdb: Db, caplog: pytest.LogCaptureFixture
) -> None:
    await seed(mdb)
    connect, calls = connector(mdb.url, fail_first=1)
    stop = asyncio.Event()
    ticks = 0

    async def wait(seconds: float) -> None:
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            stop.set()

    caplog.set_level(logging.DEBUG)
    await maintenance.run(connect, Settings(), stop, clock=lambda: NOW, wait=wait)
    [record] = [r for r in caplog.records if r.getMessage() == "maintenance tick failed"]
    assert record.fields == {"error_class": "OperationalError"}  # type: ignore[attr-defined]
    assert "CANARY-LOOP" not in " ".join(str(vars(r)) + r.getMessage() for r in caplog.records)
    assert len(calls) == 2
    assert await mdb.keys() == set()  # the second tick purged
    assert (await mdb.rows("SELECT status FROM sync_runs"))[0] == ("failed",)


async def test_the_stop_event_ends_the_loop_within_one_wait(mdb: Db) -> None:
    connect, calls = connector(mdb.url)
    stop = asyncio.Event()
    settings = Settings.model_validate({"maintenance_interval_seconds": 86_400})
    task = asyncio.create_task(maintenance.run(connect, settings, stop, clock=lambda: NOW))
    async with asyncio.timeout(WAIT):
        while not calls:
            await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, 5)  # not a day: the default wait stops with the event
    assert len(calls) == 1


async def test_cancelling_the_loop_is_never_swallowed(mdb: Db) -> None:
    """Mutation: swallow ``CancelledError`` in the loop."""
    connect, calls = connector(mdb.url)
    stop = asyncio.Event()
    settings = Settings.model_validate({"maintenance_interval_seconds": 86_400})
    task = asyncio.create_task(maintenance.run(connect, settings, stop, clock=lambda: NOW))
    async with asyncio.timeout(WAIT):
        while not calls:
            await asyncio.sleep(0.01)
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=5)
    assert done
    assert task.cancelled()


async def test_the_loop_holds_no_connection_between_ticks(mdb: Db) -> None:
    opened: list[psycopg.AsyncConnection[Any]] = []

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(mdb.url) as conn:
            opened.append(conn)
            yield conn

    stop = asyncio.Event()

    async def wait(seconds: float) -> None:
        assert all(c.closed for c in opened)
        if len(opened) == 2:
            stop.set()

    await maintenance.run(connect, Settings(), stop, clock=lambda: NOW, wait=wait)
    assert len(opened) == 2


# ---- engine.serve -----------------------------------------------------------------------------


async def seed_rig(rig: Rig) -> datetime:
    await rig.rows("UPDATE sources SET enabled = false")  # no scheduler noise
    now = datetime.now(UTC) - timedelta(hours=1)
    await rig.rows(
        "INSERT INTO sync_runs (source_id, kind, job_key, job_attempt, started_at) "
        "VALUES (%s, 'incremental', 'sync:gone', 1, %s)",
        rig.source_id,
        now - timedelta(hours=3),
    )
    await rig.rows(
        "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, run_after, "
        "created_at, updated_at) VALUES ('other', '{}', 'old', 'succeeded', 1, %s, %s, %s)",
        now - 30 * DAY,
        now - 30 * DAY,
        now - 30 * DAY,
    )
    return now


async def until(rig: Rig, query: str, expected: object) -> None:
    async with asyncio.timeout(WAIT):
        while await rig.rows(query) != expected:
            await asyncio.sleep(0.02)


async def test_serve_sweeps_and_purges_and_stops_with_the_event(rig: Rig) -> None:
    await seed_rig(rig)
    stop = asyncio.Event()
    task = asyncio.create_task(engine.serve(rig.env, stop))
    try:
        await until(rig, "SELECT status FROM sync_runs", [("failed",)])
        await until(rig, "SELECT idempotency_key FROM jobs", [])
    finally:
        stop.set()
        await asyncio.wait_for(task, WAIT)
    counts = await rig.rows("SELECT counts FROM sync_runs")
    assert counts == [({"error_class": "RunAbandoned"},)]


async def test_cancelling_serve_cancels_the_loop(rig: Rig) -> None:
    await seed_rig(rig)
    task = asyncio.create_task(engine.serve(rig.env, asyncio.Event()))
    await until(rig, "SELECT status FROM sync_runs", [("failed",)])
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=10)
    assert done
    assert task.cancelled()


async def test_run_worker_alone_runs_no_maintenance(rig: Rig) -> None:
    await seed_rig(rig)
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run_worker(rig.env, stop, poll_seconds=0.01))
    await asyncio.sleep(0.5)
    stop.set()
    await asyncio.wait_for(task, WAIT)
    assert await rig.rows("SELECT status FROM sync_runs") == [("running",)]
    assert await rig.rows("SELECT idempotency_key FROM jobs") == [("old",)]


async def test_cancelling_during_a_tick_is_never_swallowed(mdb: Db) -> None:
    """Mutation: swallow ``CancelledError`` in the loop (``except BaseException``)."""
    entered = asyncio.Event()

    @asynccontextmanager
    async def connect() -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        entered.set()
        await asyncio.sleep(3600)
        yield None  # type: ignore[misc]

    task = asyncio.create_task(
        maintenance.run(connect, Settings(), asyncio.Event(), clock=lambda: NOW)
    )
    await asyncio.wait_for(entered.wait(), WAIT)
    task.cancel()
    done, _ = await asyncio.wait({task}, timeout=5)
    assert done
    assert task.cancelled()
