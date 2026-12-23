"""``brain.core.scheduler`` (M02-5 criterion 3, amendments M02-9 1, M02-10 7 and 8, M02-11 5, 6)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.config import Settings
from brain.core import jobs, scheduler
from brain.core.catalog import sources
from brain.core.job_types import InvalidJob
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.permission_policy import Freshness

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
NOW = datetime(2030, 1, 1, 12, 0, 30, tzinfo=UTC)
DAY = 86_400
WIDE = Freshness(366 * DAY)


@pytest.fixture
async def conn(engine_url: str) -> Any:
    async with await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as connection:
        yield connection


async def add(
    conn: AConn,
    name: str,
    *,
    schedule: str | None = "*/5 * * * *",
    reconcile: str | None = "0 3 * * *",
    enabled: bool = True,
    connector_type: str = "fake",
) -> UUID:
    created = await sources.upsert(
        conn,
        name=name,
        connector_type=connector_type,
        schedule=schedule,
        reconcile_schedule=reconcile,
        enabled=enabled,
    )
    return created.id


async def queued(conn: AConn) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(
        "SELECT kind, idempotency_key, payload, run_after, state FROM jobs ORDER BY idempotency_key"
    )
    return [tuple(r) for r in await cursor.fetchall()]


def warnings(caplog: pytest.LogCaptureFixture, containing: str) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == "brain.core.scheduler" and containing in r.getMessage()
    ]


async def test_a_due_source_gets_a_sync_job_and_a_reconcile_job_with_the_specified_keys(
    conn: AConn,
) -> None:
    source_id = await add(conn, "due")
    scheduled = await scheduler.tick(conn, NOW, WIDE)
    sync_due = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
    reconcile_due = datetime(2030, 1, 1, 3, 0, tzinfo=UTC)
    assert {(j.kind, j.source_id, j.due) for j in scheduled} == {
        ("sync", source_id, sync_due),
        ("reconcile", source_id, reconcile_due),
    }
    assert await queued(conn) == [
        (
            "reconcile",
            f"reconcile:{source_id}:2030-01-01T03:00:00Z",
            {"source_id": str(source_id)},
            reconcile_due,
            "queued",
        ),
        (
            "sync",
            f"sync:{source_id}:2030-01-01T12:00:00Z",
            {"source_id": str(source_id)},
            sync_due,
            "queued",
        ),
    ]


async def test_sources_without_a_schedule_and_disabled_sources_get_no_job(conn: AConn) -> None:
    await add(conn, "no-schedule", schedule=None, reconcile=None)
    await add(conn, "disabled", enabled=False)
    only_reconcile = await add(conn, "only-reconcile", schedule=None)
    scheduled = await scheduler.tick(conn, NOW, WIDE)
    assert [(j.kind, j.source_id) for j in scheduled] == [("reconcile", only_reconcile)]
    assert len(await queued(conn)) == 1


async def test_running_tick_twice_enqueues_once(conn: AConn) -> None:
    await add(conn, "twice")
    first = await scheduler.tick(conn, NOW, WIDE)
    second = await scheduler.tick(conn, NOW + timedelta(seconds=20), WIDE)  # the same due times
    assert [j.job_id for j in first] == [j.job_id for j in second]
    assert len(await queued(conn)) == 2


async def test_two_concurrent_ticks_enqueue_once(engine_url: str) -> None:
    """Two processes: each with its own connection, ticking at the same moment. Run many times so
    both are in the conflict path at once."""
    async with (
        await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as one,
        await psycopg.AsyncConnection.connect(engine_url, autocommit=True) as two,
    ):
        await add(one, "concurrent")
        for minute in range(20):
            at = NOW + timedelta(minutes=minute * 5)
            left, right = await asyncio.gather(
                scheduler.tick(one, at, WIDE), scheduler.tick(two, at, WIDE)
            )
            assert [(j.kind, j.job_id) for j in left] == [(j.kind, j.job_id) for j in right]
        cursor = await one.execute("SELECT count(*), count(DISTINCT idempotency_key) FROM jobs")
        total = await cursor.fetchone()
        assert total is not None
        assert total[0] == total[1]


async def test_a_later_due_time_is_a_new_job_and_a_long_pause_is_not_a_backlog(
    conn: AConn,
) -> None:
    """Changed by M12-20 decision 7: each job is done before the next due time, which a job still
    in the queue would hold (``test_scheduler_holds.py``)."""

    async def finish() -> None:
        await conn.execute("UPDATE jobs SET state = 'succeeded' WHERE state = 'queued'")

    source_id = await add(conn, "later", reconcile=None)
    await scheduler.tick(conn, NOW, WIDE)
    await finish()
    await scheduler.tick(conn, NOW + timedelta(minutes=5), WIDE)
    assert len(await queued(conn)) == 2
    await finish()
    await scheduler.tick(conn, NOW + timedelta(days=3), WIDE)  # nothing ran for three days
    keys = [row[1] for row in await queued(conn)]
    assert len(keys) == 3  # one more, for the latest due time only
    assert f"sync:{source_id}:2030-01-04T12:00:00Z" in keys


async def test_the_job_is_due_at_its_due_time_not_at_the_tick(conn: AConn) -> None:
    source_id = await add(conn, "runafter", reconcile=None)
    await scheduler.tick(conn, NOW + timedelta(minutes=2), WIDE)
    job_id = await jobs.enqueue(conn, "sync", {}, f"sync:{source_id}:2030-01-01T12:00:00Z")
    job = await jobs.get(conn, job_id)
    assert job is not None
    assert job.run_after == datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


async def test_an_invalid_schedule_is_logged_without_its_text_and_the_others_run(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    broken = await add(conn, "broken", schedule="LEAK-CANARY * * * *", reconcile="bad bad")
    good = await add(conn, "good", reconcile=None)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        scheduled = await scheduler.tick(conn, NOW, WIDE)
    assert [(j.kind, j.source_id) for j in scheduled] == [("sync", good)]
    invalid = warnings(caplog, "invalid schedule")
    assert {(r.fields["source_id"], r.fields["schedule_kind"]) for r in invalid} == {  # type: ignore[attr-defined]
        (str(broken), "sync"),
        (str(broken), "reconcile"),
    }
    assert "LEAK-CANARY" not in caplog.text
    assert "bad bad" not in caplog.text


async def test_a_clock_that_is_not_utc_is_refused(conn: AConn) -> None:
    with pytest.raises(InvalidJob):
        await scheduler.tick(conn, datetime(2030, 1, 1, 12, 0), WIDE)  # naive


# --- amendments M02-9 1 and M02-10 8: the freshness warning ------------------------------------


def fields(record: logging.LogRecord) -> dict[str, Any]:
    return dict(record.fields)  # type: ignore[attr-defined]


async def test_a_daily_reconcile_under_a_two_day_window_gives_no_warning(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await add(conn, "daily", reconcile="0 3 * * *")
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, NOW, Freshness(2 * DAY))
    assert warnings(caplog, "freshness") == []


async def test_a_weekly_reconcile_under_a_one_day_window_warns_and_still_enqueues(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    source_id = await add(conn, "weekly", reconcile="0 3 * * 1")
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        scheduled = await scheduler.tick(conn, NOW, Freshness(DAY))
    found = warnings(caplog, "freshness")
    assert len(found) == 1
    assert fields(found[0]) == {
        "source_id": str(source_id),
        "connector_type": "fake",
        "reconcile_gap_seconds": 7 * DAY,
        "freshness_seconds": DAY,
    }
    assert {j.kind for j in scheduled} == {"sync", "reconcile"}  # still scheduled
    assert len(await queued(conn)) == 2


async def test_a_schedule_whose_long_gap_crosses_the_end_of_the_span_warns(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    source_id = await add(conn, "yearly", reconcile="0 0,1 1 1 *")
    june = datetime(2030, 6, 1, 12, 0, tzinfo=UTC)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, june, Freshness(2 * DAY))
    found = warnings(caplog, "reconcile schedule cannot meet the permission freshness window")
    assert [(fields(r)["source_id"], fields(r)["reconcile_gap_seconds"]) for r in found] == [
        (str(source_id), 364 * DAY + 23 * 3600)
    ]


async def test_a_per_type_override_of_zero_warns_for_every_source_of_that_type(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    wiki_one = await add(conn, "wiki-one", connector_type="wiki")
    wiki_two = await add(conn, "wiki-two", connector_type="wiki")
    other = await add(conn, "other", connector_type="fake")
    freshness = freshness_from_settings(
        Settings(permission_freshness_seconds=2 * DAY, permission_freshness={"wiki": 0})
    )
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, NOW, freshness)
    ids = {fields(r)["source_id"] for r in warnings(caplog, "freshness")}
    assert ids == {str(wiki_one), str(wiki_two)}
    assert str(other) not in ids


async def test_a_source_without_a_reconcile_schedule_gets_the_same_warning(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    source_id = await add(conn, "never-reconciled", reconcile=None)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, NOW, Freshness(DAY))
    found = warnings(caplog, "freshness")
    assert len(found) == 1
    assert fields(found[0])["source_id"] == str(source_id)
    assert fields(found[0])["reconcile_gap_seconds"] is None


async def test_one_warning_per_source_and_tick(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await add(conn, "weekly", reconcile="0 3 * * 1")
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, NOW, Freshness(DAY))
        await scheduler.tick(conn, NOW + timedelta(seconds=10), Freshness(DAY))
    assert len(warnings(caplog, "freshness")) == 2  # one per tick


async def test_the_warning_carries_nothing_but_the_ids_and_durations(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await add(conn, "LEAK-CANARY-name", reconcile="0 3 * * 1")
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.tick(conn, NOW, Freshness(DAY))
    assert "LEAK-CANARY" not in caplog.text
    assert set(fields(warnings(caplog, "freshness")[0])) == {
        "source_id",
        "connector_type",
        "reconcile_gap_seconds",
        "freshness_seconds",
    }


# --- amendment M02-10 7: overrides of types that are not registered ----------------------------


def test_an_override_for_an_unregistered_type_warns_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        scheduler.warn_unregistered_overrides({"wiki", "typo", "git-hub"}, {"wiki", "git-hub"})
    found = warnings(caplog, "not registered")
    assert [fields(r) for r in found] == [{"connector_type": "typo"}]


async def test_run_warns_at_start_up_not_on_every_tick(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    stop = asyncio.Event()
    waits: list[float] = []

    async def wait(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 3:
            stop.set()

    @asynccontextmanager
    async def connect() -> Any:
        yield conn

    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.run(
            connect,
            WIDE,
            stop,
            tick_seconds=7.0,
            overrides={"typo"},
            registered={"fake"},
            clock=lambda: NOW,
            wait=wait,
        )
    assert waits == [7.0, 7.0, 7.0]
    assert len(warnings(caplog, "not registered")) == 1


# --- the loop -------------------------------------------------------------------------------


async def test_the_loop_survives_a_failing_tick_and_logs_only_the_class(
    conn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    stop = asyncio.Event()
    calls = 0

    @asynccontextmanager
    async def connect() -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("LEAK-CANARY database away")
        yield conn

    async def wait(seconds: float) -> None:
        if calls >= 2:
            stop.set()

    await add(conn, "survivor", reconcile=None)
    with caplog.at_level(logging.WARNING, logger="brain.core.scheduler"):
        await scheduler.run(connect, WIDE, stop, tick_seconds=1.0, clock=lambda: NOW, wait=wait)
    assert [fields(r) for r in warnings(caplog, "tick failed")] == [{"error_class": "RuntimeError"}]
    assert "LEAK-CANARY" not in caplog.text
    assert len(await queued(conn)) == 1  # the second tick worked


async def test_cancelling_the_loop_is_never_swallowed(conn: AConn) -> None:
    stop = asyncio.Event()
    started = asyncio.Event()

    async def wait(seconds: float) -> None:
        started.set()
        await asyncio.Event().wait()

    @asynccontextmanager
    async def connect() -> Any:
        yield conn

    task = asyncio.create_task(
        scheduler.run(connect, WIDE, stop, tick_seconds=1.0, clock=lambda: NOW, wait=wait)
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_stopping_ends_the_loop_with_the_default_wait(conn: AConn) -> None:
    stop = asyncio.Event()

    @asynccontextmanager
    async def connect() -> Any:
        stop.set()  # asked to stop during the first tick
        yield conn

    await asyncio.wait_for(
        scheduler.run(connect, WIDE, stop, tick_seconds=3600.0, clock=lambda: NOW), 10
    )
