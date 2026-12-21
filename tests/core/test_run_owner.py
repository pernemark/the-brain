"""Run ownership and fenced writes (M12-9 criteria 2 and 3). Real PostgreSQL; the connector and
the store are fakes. Synthetic data only.

Mutations (each turns the named tests red): drop ``job_attempt`` from the ``DO UPDATE`` set of
``runs.start`` (the reconcile retry keeps attempt 1), drop ``AND job_attempt = %s`` from the
fenced writes (``test_attempt_one_cannot_write_counts_after_attempt_two_revived_the_row``), drop
``AND status = 'running'`` from ``finish`` (``test_a_swept_run_...``)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain.core import ingest, reconcile
from brain.core.catalog import runs
from brain.core.catalog.errors import InvalidInput
from brain.core.connector_errors import ConnectorError
from brain.core.engine_errors import RunAbandoned
from brain.core.run_sweep import sweep
from tests.core.engine_support import Pause, Rig, make_job
from tests.core.pipeline_support import triggers

pytestmark = pytest.mark.anyio
NOW = datetime(2031, 1, 1, tzinfo=UTC)


class Boom(Exception):
    pass


async def owners(rig: Rig) -> list[tuple[str, str, int | None, str]]:
    return [
        (r[0], r[1], r[2], r[3])
        for r in await rig.rows(
            "SELECT kind, job_key, job_attempt, status FROM sync_runs ORDER BY started_at, id"
        )
    ]


async def test_a_sync_row_carries_the_key_and_the_attempt_of_its_job(rig: Rig) -> None:
    rig.add("a")
    await rig.sync("sync:own:1")
    assert await owners(rig) == [("backfill", "sync:own:1", 1, "succeeded")]


async def test_a_sync_retried_after_a_failure_has_one_row_per_attempt(rig: Rig) -> None:
    rig.add("a")
    job = make_job("sync", rig.source_id, "sync:own:2")
    rig.connector.fail_changes = Boom()
    with pytest.raises(ConnectorError):
        await ingest.sync(rig.env, job)
    rig.connector.fail_changes = None
    await ingest.sync(rig.env, replace(job, attempts=2))
    assert await owners(rig) == [
        ("backfill", "sync:own:2", 1, "failed"),
        ("backfill", "sync:own:2", 2, "succeeded"),
    ]


async def test_a_reconcile_retried_has_one_row_whose_attempt_moves(rig: Rig) -> None:
    """Mutation: drop ``job_attempt`` from the ``DO UPDATE`` set."""
    rig.add("a")
    job = make_job("reconcile", rig.source_id, "reconcile:own:1")
    rig.connector.fail_changes = None
    original = rig.connector.discover

    async def failing(source: Any) -> Any:
        raise Boom

    rig.connector.discover = failing  # type: ignore[method-assign]
    with pytest.raises(ConnectorError):
        await reconcile.reconcile(rig.env, job)
    assert await owners(rig) == [("reconcile", "reconcile:own:1", 1, "failed")]
    rig.connector.discover = original  # type: ignore[method-assign]
    await reconcile.reconcile(rig.env, replace(job, attempts=2))
    assert await owners(rig) == [("reconcile", "reconcile:own:1", 2, "succeeded")]


@pytest.mark.parametrize("attempt", [True, 0, -1, "1", 1.0, None])
async def test_a_bad_attempt_is_refused_before_any_write(rig: Rig, attempt: Any) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        with pytest.raises(InvalidInput):
            await runs.start(conn, rig.source_id, "backfill", NOW, job_key="k", job_attempt=attempt)
    assert await rig.rows("SELECT id FROM sync_runs") == []


@pytest.mark.parametrize("key", [None, "", "  ", 1, b"k"])
async def test_a_bad_key_is_refused_before_any_write(rig: Rig, key: Any) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        with pytest.raises(InvalidInput):
            await runs.start(conn, rig.source_id, "backfill", NOW, job_key=key, job_attempt=1)
    assert await rig.rows("SELECT id FROM sync_runs") == []


# ---- criterion 3: fenced writes ---------------------------------------------------------------


async def swept_at_the_hook(rig: Rig, job: Any, **kwargs: Any) -> BaseException | None:
    """Run ``ingest.sync``, sweep its run while it waits in ``changes``; return what it raised."""
    pause = Pause()
    rig.connector.hooks["changes"] = pause
    task = asyncio.create_task(ingest.sync(rig.env, job, **kwargs))
    await asyncio.wait_for(pause.reached.wait(), 20)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        swept = await sweep(conn, datetime.now(UTC), timedelta(0))
    assert len(swept) == 1  # its job row does not exist: no live lease
    pause.release()
    done, _ = await asyncio.wait({task}, timeout=20)
    assert done
    return task.exception()


async def test_a_swept_run_stays_failed_and_its_old_handler_raises_run_abandoned(rig: Rig) -> None:
    """Mutation: drop ``AND status = 'running'`` from ``finish``."""
    rig.add("a")
    found = await swept_at_the_hook(
        rig, make_job("sync", rig.source_id, "sync:own:3"), after_run=("extract",)
    )
    assert type(found) is RunAbandoned
    assert await rig.runs() == [("backfill", "failed", {"error_class": "RunAbandoned"})]
    assert await triggers(rig) == []


async def test_a_failure_of_a_swept_run_is_logged_and_the_original_error_is_raised(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.add("a")
    rig.connector.fail_changes = Boom()
    caplog.set_level(logging.DEBUG)
    found = await swept_at_the_hook(rig, make_job("sync", rig.source_id, "sync:own:4"))
    assert type(found) is ConnectorError
    assert await rig.runs() == [("backfill", "failed", {"error_class": "RunAbandoned"})]
    [record] = [r for r in caplog.records if r.getMessage() == "run not owned"]
    assert set(record.fields) == {"run_id", "error_class"}  # type: ignore[attr-defined]


async def test_attempt_one_cannot_write_counts_after_attempt_two_revived_the_row(rig: Rig) -> None:
    """Mutation: drop ``AND job_attempt = %s``."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        first = await runs.start(
            conn, rig.source_id, "reconcile", NOW, job_key="reconcile:own:2", job_attempt=1
        )
        second = await runs.start(
            conn, rig.source_id, "reconcile", NOW, job_key="reconcile:own:2", job_attempt=2
        )
        assert first == second
        assert await runs.set_counts(conn, first, {"added": 9}, job_attempt=1) is False
        assert await runs.finish(conn, first, "failed", {"x": 1}, NOW, job_attempt=1) is False
        assert await rig.runs() == [("reconcile", "running", {})]
        assert await runs.set_counts(conn, first, {"added": 2}, job_attempt=2) is True
        assert await runs.finish(conn, first, "succeeded", {"added": 2}, NOW, job_attempt=2)
        assert await runs.finish(conn, first, "failed", {"x": 1}, NOW, job_attempt=2) is False
    assert await rig.runs() == [("reconcile", "succeeded", {"added": 2})]
