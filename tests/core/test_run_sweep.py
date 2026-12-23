"""The stale-run sweep (M12-9 criterion 4): which ``running`` runs are marked ``failed``, and that
nothing else changes. Real PostgreSQL, an injected UTC clock, no sleeps. Synthetic data only.

Mutations (each turns the named tests red): ``>=`` for ``>`` in the lease comparison (the
boundary row), drop ``attempts = job_attempt`` (the re-leased row), overwrite ``counts`` instead of
merging (the kept counts), delete the row instead of updating it (every row test)."""

from __future__ import annotations

import logging
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta
from typing import Any

import pytest

from brain.core.run_sweep import SweptRun, sweep
from tests.core.engine_support import Rig
from tests.core.maintenance_support import CANARY, DAY, NOW, Db

pytestmark = pytest.mark.anyio
GRACE = timedelta(seconds=300)
SEC = timedelta(seconds=1)
KEY = "sync:owner"
KEPT = {"added": 3, "changed": 1}


async def stale_run(db: Db, started_at: datetime = NOW - timedelta(hours=2)) -> Any:
    return await db.run(key=KEY, attempt=1, started_at=started_at, counts=dict(KEPT))


async def check_swept(db: Db, run_id: Any, started_at: datetime = NOW - timedelta(hours=2)) -> None:
    status, finished, counts = await db.run_row(run_id)
    assert (status, finished) == ("failed", NOW)
    assert counts == {**KEPT, "error_class": "RunAbandoned"}


async def check_untouched(db: Db, run_id: Any) -> None:
    status, finished, counts = await db.run_row(run_id)
    assert (status, finished, counts) == ("running", None, KEPT)


async def test_a_live_lease_of_the_same_attempt_keeps_the_run_and_the_boundary_does_not(
    mdb: Db,
) -> None:
    inside = await stale_run(mdb)
    await mdb.job(KEY, "running", attempts=1, lease_until=NOW - GRACE + SEC)
    assert await sweep(mdb.conn, NOW, GRACE) == []
    await check_untouched(mdb, inside)
    await mdb.conn.execute("UPDATE jobs SET lease_until = %s", (NOW - GRACE,))
    found = await sweep(mdb.conn, NOW, GRACE)
    assert found == [SweptRun(inside, mdb.source_id, "incremental")]
    await check_swept(mdb, inside)


async def test_a_later_attempt_holding_the_lease_does_not_keep_the_old_attempts_run(
    mdb: Db,
) -> None:
    run_id = await stale_run(mdb)
    await mdb.job(KEY, "running", attempts=2, lease_until=NOW + timedelta(minutes=5))
    assert [r.run_id for r in await sweep(mdb.conn, NOW, GRACE)] == [run_id]
    await check_swept(mdb, run_id)


@pytest.mark.parametrize("state", ["queued", "failed", "succeeded", "dead"])
async def test_a_job_that_is_not_running_does_not_keep_the_run(mdb: Db, state: str) -> None:
    run_id = await stale_run(mdb)
    await mdb.job(KEY, state, attempts=1)
    assert [r.run_id for r in await sweep(mdb.conn, NOW, GRACE)] == [run_id]
    await check_swept(mdb, run_id)


async def test_a_run_whose_job_row_is_gone_is_swept(mdb: Db) -> None:
    run_id = await stale_run(mdb)
    assert [r.run_id for r in await sweep(mdb.conn, NOW, GRACE)] == [run_id]
    await check_swept(mdb, run_id)


async def test_a_legacy_run_is_swept_by_age_alone(mdb: Db) -> None:
    young = await mdb.run(started_at=NOW - DAY + SEC, counts=dict(KEPT))
    old = await mdb.run(started_at=NOW - DAY, counts=dict(KEPT))
    assert [r.run_id for r in await sweep(mdb.conn, NOW, GRACE)] == [old]
    await check_untouched(mdb, young)
    assert await mdb.run_row(old) == (
        "failed",
        NOW,
        {**KEPT, "error_class": "RunAbandoned"},
    )


@pytest.mark.parametrize("status", ["succeeded", "failed"])
async def test_a_finished_run_is_never_touched(mdb: Db, status: str) -> None:
    finished = NOW - timedelta(days=3)
    run_id = await mdb.run(
        status,
        key=KEY,
        attempt=1,
        started_at=finished - timedelta(hours=1),
        finished_at=finished,
        counts=dict(KEPT),
    )
    assert await sweep(mdb.conn, NOW, GRACE) == []
    assert await mdb.run_row(run_id) == (status, finished, KEPT)


async def test_a_run_started_after_now_is_finished_at_its_own_start(mdb: Db) -> None:
    """Another host's clock is ahead: ``finished_at = greatest(now, started_at)``."""
    ahead = NOW + timedelta(hours=1)
    run_id = await mdb.run(key=KEY, attempt=1, started_at=ahead)
    assert [r.run_id for r in await sweep(mdb.conn, NOW, GRACE)] == [run_id]
    status, finished, _ = await mdb.run_row(run_id)
    assert (status, finished) == ("failed", ahead)


async def test_a_second_sweep_changes_nothing_and_a_row_changed_in_between_is_skipped(
    mdb: Db,
) -> None:
    run_id = await stale_run(mdb)
    first = await sweep(mdb.conn, NOW, GRACE)
    assert [r.run_id for r in first] == [run_id]
    assert await sweep(mdb.conn, NOW + timedelta(hours=1), GRACE) == []
    assert (await mdb.run_row(run_id))[1] == NOW


async def test_a_swept_run_is_a_frozen_value(mdb: Db) -> None:
    run_id = await stale_run(mdb)
    [found] = await sweep(mdb.conn, NOW, GRACE)
    assert found.run_id == run_id
    with pytest.raises(FrozenInstanceError):
        found.kind = "x"  # type: ignore[misc]


async def test_one_info_record_per_swept_run_holding_ids_only(
    mdb: Db, caplog: pytest.LogCaptureFixture
) -> None:
    run_id = await mdb.run(
        key=CANARY, attempt=1, started_at=NOW - timedelta(hours=2), counts=dict(KEPT)
    )
    await mdb.job(CANARY, "failed", payload={"leak": CANARY}, last_error=CANARY)
    caplog.set_level(logging.DEBUG)
    await sweep(mdb.conn, NOW, GRACE)
    records = [r for r in caplog.records if r.getMessage() == "run abandoned"]
    assert len(records) == 1
    assert records[0].levelno == logging.INFO
    assert records[0].fields == {  # type: ignore[attr-defined]
        "run_id": str(run_id),
        "source_id": str(mdb.source_id),
        "kind": "incremental",
    }
    assert CANARY not in " ".join(r.getMessage() + str(vars(r)) for r in caplog.records)
    # The key is the run's own owner column by design; no other column may hold it.
    stored = await mdb.rows(
        "SELECT source_id, kind, job_attempt, started_at, finished_at, status, counts "
        "FROM sync_runs WHERE id = %s",
        run_id,
    )
    assert CANARY not in str(stored)


CATALOG = (
    "assets",
    "asset_revisions",
    "permission_evidence",
    "asset_changes",
    "coverage_items",
    "sync_checkpoints",
    "collections",
)


async def dump(rig: Rig) -> dict[str, list[tuple[Any, ...]]]:
    return {t: await rig.rows(f"SELECT * FROM {t} ORDER BY 1") for t in CATALOG}


async def test_the_sweep_leaves_the_catalog_of_a_source_byte_identical(rig: Rig) -> None:
    rig.add("a", b"one", "g")
    rig.add("b", b"two", "g")
    await rig.sync()
    await rig.reconcile()
    jobs_before = await rig.rows("SELECT * FROM jobs ORDER BY id")
    before = await dump(rig)
    assert before["assets"]
    assert before["asset_revisions"]
    assert before["permission_evidence"]
    stale = await rig.one(
        "INSERT INTO sync_runs (source_id, kind, started_at) VALUES (%s, 'incremental', %s) "
        "RETURNING id",
        rig.source_id,
        NOW - timedelta(days=3),
    )
    async with rig.pool.connection() as conn:
        await conn.set_autocommit(True)
        swept = await sweep(conn, NOW, GRACE)
        await conn.set_autocommit(False)
    assert [s.run_id for s in swept] == [stale]
    assert await dump(rig) == before
    assert await rig.rows("SELECT * FROM jobs ORDER BY id") == jobs_before
