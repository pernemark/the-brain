"""One source's row or failure does not stop the scheduler (``docs/work/M12-27.md``). Real
PostgreSQL; the unreadable rows are written with SQL. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import cron_calc, jobs, scheduler
from brain.core.catalog import sources
from tests.core.engine_support import Rig
from tests.core.test_engine import job_of, working
from tests.core.test_scheduler import NOW, WIDE, add, queued

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
DIGITS = "7" * 5000
BAD_CONFIG = f"UPDATE sources SET config = '{{\"n\": {DIGITS}}}'::jsonb WHERE id = %s"
BAD_TIME = "UPDATE sources SET created_at = 'infinity' WHERE id = %s"
BOTH = (scheduler.SYNC, scheduler.RECONCILE)


@pytest.fixture
async def conn(engine_url: str) -> Any:
    async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as connection:
        yield connection


async def three(conn: AConn) -> tuple[UUID, UUID, UUID]:
    """Added out of order; by name the second is in the middle."""
    last = await add(conn, "c-last")
    middle = await add(conn, "b-middle")
    first = await add(conn, "a-first")
    return first, middle, last


def records(caplog: pytest.LogCaptureFixture) -> list[tuple[str, dict[str, Any]]]:
    return [
        (r.getMessage(), dict(r.fields))  # type: ignore[attr-defined]
        for r in caplog.records
        if r.name == "brain.core.scheduler"
    ]


async def jobs_of(conn: AConn) -> set[tuple[str, str]]:
    return {(row[0], row[2]["source_id"]) for row in await queued(conn)}


async def one_tick_of_the_loop(conn: AConn) -> None:
    """``scheduler.run`` for one tick, so that a failed tick is logged as in the service."""
    stop = asyncio.Event()

    async def wait(seconds: float) -> None:
        stop.set()

    class Connected:
        async def __aenter__(self) -> AConn:
            return conn

        async def __aexit__(self, *exc: object) -> None:
            return None

    await scheduler.run(Connected, WIDE, stop, tick_seconds=1.0, clock=lambda: NOW, wait=wait)


@pytest.mark.parametrize("damage", [BAD_CONFIG, BAD_TIME], ids=["settings", "time"])
async def test_an_unreadable_row_stops_no_schedule(
    conn: AConn, caplog: pytest.LogCaptureFixture, damage: str
) -> None:
    """Criteria 1 and 3."""
    first, middle, last = await three(conn)
    await conn.execute(damage.encode(), (middle,))
    with pytest.raises((ValueError, psycopg.DataError)):  # the row really is unreadable
        await sources.get(conn, middle)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await one_tick_of_the_loop(conn)
    assert await jobs_of(conn) == {
        (kind, str(source)) for source in (first, middle, last) for kind in BOTH
    }
    assert records(caplog) == []


async def test_the_jobs_of_an_unreadable_source_die_and_the_others_succeed(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 2: through the real worker."""
    ids: dict[str, UUID] = {}
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        await sources.disable(conn, rig.source_id)
        for name in ("a-first", "b-middle", "c-last"):
            ids[name] = await add(conn, name, reconcile=None, connector_type=rig.connector_type)
        await conn.execute(BAD_CONFIG.encode(), (ids["b-middle"],))
    rig.add("a", b"one", "g")
    offset = timedelta(0)

    def clock() -> datetime:  # the queue's time: real, and later after each failed attempt
        return datetime.now(UTC) + offset

    with caplog.at_level(logging.INFO):
        async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
            ticked = await scheduler.tick(conn, datetime.now(UTC), WIDE)
        job_ids = {job.source_id: job.job_id for job in ticked}
        assert set(job_ids) == set(ids.values())
        bad = job_ids[ids["b-middle"]]
        others = [job_ids[ids["a-first"]], job_ids[ids["c-last"]]]
        async with working(rig, clock=clock, heartbeat_seconds=5, lease_seconds=30):
            async with asyncio.timeout(60):
                while True:
                    job = await job_of(rig, bad)
                    done = [(await job_of(rig, other)).state == "succeeded" for other in others]
                    if job.state == "dead" and all(done):
                        break
                    if job.state == "failed":
                        offset = timedelta(days=job.attempts)  # past the retry delay
                    await asyncio.sleep(0.05)
    assert (job.attempts, job.last_error) == (job.max_attempts, "ValueError")
    assert await rig.rows("SELECT 1 FROM sync_runs WHERE source_id = %s", ids["b-middle"]) == []
    assert DIGITS[:20] not in json.dumps([job.payload, job.last_error])
    assert DIGITS[:20] not in caplog.text
    assert not any(DIGITS[:20] in str(getattr(r, "fields", "")) for r in caplog.records)


def broken(original: Callable[..., Any], schedule: str, error: Exception) -> Callable[..., Any]:
    def wrapper(expression: str, now: datetime) -> Any:
        if expression == schedule:
            raise error
        return original(expression, now)

    return wrapper


async def test_another_error_of_one_source_is_contained(
    conn: AConn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 4: the due time of one schedule of one source raises."""
    first, middle, last = await three(conn)
    await conn.execute("UPDATE sources SET schedule = '*/7 * * * *' WHERE id = %s", (middle,))
    monkeypatch.setattr(
        scheduler,
        "previous_at_or_before",
        broken(cron_calc.previous_at_or_before, "*/7 * * * *", OverflowError("LEAK-CANARY")),
    )
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await one_tick_of_the_loop(conn)
    expected = {(kind, str(source)) for source in (first, middle, last) for kind in BOTH}
    assert await jobs_of(conn) == expected - {("sync", str(middle))}
    assert records(caplog) == [
        (
            "scheduling a source failed",
            {"source_id": str(middle), "schedule_kind": "sync", "error_class": "OverflowError"},
        )
    ]
    assert "LEAK-CANARY" not in caplog.text


async def test_an_error_of_the_freshness_warning_is_contained(
    conn: AConn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, middle, last = await three(conn)
    await conn.execute(
        "UPDATE sources SET reconcile_schedule = '0 4 * * *' WHERE id = %s", (middle,)
    )
    monkeypatch.setattr(
        scheduler,
        "longest_gap",
        broken(cron_calc.longest_gap, "0 4 * * *", OverflowError("LEAK-CANARY")),
    )
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await one_tick_of_the_loop(conn)
    assert await jobs_of(conn) == {
        (kind, str(source)) for source in (first, middle, last) for kind in BOTH
    }
    assert [fields["source_id"] for _, fields in records(caplog)] == [str(middle)]


async def test_a_database_error_ends_the_tick_and_the_next_one_works(
    conn: AConn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    await three(conn)
    enqueue = jobs.enqueue
    calls = 0

    async def failing_once(*args: Any, **kwargs: Any) -> UUID:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise psycopg.OperationalError("LEAK-CANARY")
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(jobs, "enqueue", failing_once)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await one_tick_of_the_loop(conn)
        assert calls == 1  # nothing after the error
        assert await queued(conn) == []
        assert records(caplog) == [("scheduler tick failed", {"error_class": "OperationalError"})]
        await one_tick_of_the_loop(conn)
    assert len(await queued(conn)) == 6


async def test_a_cancelled_tick_is_cancelled(conn: AConn, monkeypatch: pytest.MonkeyPatch) -> None:
    await three(conn)
    calls = 0

    async def cancelled(*args: Any, **kwargs: Any) -> UUID:
        nonlocal calls
        calls += 1
        raise asyncio.CancelledError

    monkeypatch.setattr(jobs, "enqueue", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await scheduler.tick(conn, NOW, WIDE)
    assert calls == 1


async def test_a_disabled_and_a_removed_source_are_not_listed(conn: AConn) -> None:
    """Criterion 5."""
    on = await add(conn, "on")
    await add(conn, "off", enabled=False)
    removed = await add(conn, "removed")
    await conn.execute(
        "UPDATE sources SET enabled = false, removed_at = now() WHERE id = %s", (removed,)
    )
    assert await sources.list_scheduled(conn) == [
        sources.Scheduled(on, "fake", "*/5 * * * *", "0 3 * * *")
    ]
