"""Query plans at production queue sizes (M12-9 criterion 11): no sequential scan of ``jobs`` or
``sync_runs`` in the lease, bury, heartbeat, purge, newest-job and sweep statements, with 240 000
jobs and 50 000 runs. Real PostgreSQL. Synthetic data only.

Mutation: drop ``jobs_finished_idx`` (the purge plan shows a sequential scan)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from brain.config import Settings
from brain.core import job_retention, jobs, run_sweep, scheduled_holds
from brain.core.maintenance_policy import unowned_started_before
from tests.core.maintenance_support import NOW, Db

pytestmark = pytest.mark.anyio
HOUR = timedelta(hours=1)
OLD = NOW - timedelta(days=40)
SEED = (
    # 200 000 succeeded and 20 000 dead (old), 20 000 queued (half due), 200 running with
    # expired leases and 200 with live ones.
    "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, max_attempts, run_after, "
    "lease_owner, lease_until, created_at, updated_at) "
    "SELECT kind, jsonb_build_object('source_id', (mod(g, 100))::text), "
    "'seed-' || label || g, state, "
    "attempts, 5, run_after, CASE WHEN state = 'running' THEN 'w' END, lease, %(old)s, updated "
    "FROM (SELECT g, label, state, "
    "CASE WHEN mod(g, 3) = 0 THEN 'sync' WHEN mod(g, 3) = 1 THEN 'reconcile' "
    "ELSE 'other' END AS kind, "
    "CASE WHEN state IN ('queued') THEN 0 ELSE 1 END AS attempts, "
    "CASE WHEN label = 'q' AND mod(g, 2) = 0 THEN %(future)s ELSE %(old)s END AS run_after, "
    "CASE WHEN state = 'running' THEN CASE WHEN label = 'e' THEN %(past)s ELSE %(future)s END END "
    "AS lease, "
    "CASE WHEN state IN ('succeeded', 'dead') THEN %(old)s - (mod(g, 50)) * interval '1 hour' "
    "ELSE %(old)s END AS updated "
    "FROM (SELECT g, 's' AS label, 'succeeded' AS state FROM generate_series(1, 200000) g "
    "UNION ALL SELECT g, 'd', 'dead' FROM generate_series(1, 20000) g "
    "UNION ALL SELECT g, 'q', 'queued' FROM generate_series(1, 20000) g "
    "UNION ALL SELECT g, 'e', 'running' FROM generate_series(1, 200) g "
    "UNION ALL SELECT g, 'l', 'running' FROM generate_series(1, 200) g) x) y"
)
RUNS = (
    "INSERT INTO sync_runs (source_id, kind, job_key, job_attempt, started_at, finished_at, "
    "status) "
    "SELECT %(source)s, 'incremental', 'seed-s' || g, 1, %(old)s, "
    "CASE WHEN g <= 100 THEN NULL ELSE %(old)s END, "
    "CASE WHEN g <= 100 THEN 'running' ELSE 'succeeded' END FROM generate_series(1, 50000) g"
)


@pytest.fixture
async def big(mdb: Db) -> Db:
    params = {"old": OLD, "future": NOW + HOUR, "past": NOW - HOUR, "source": mdb.source_id}
    await mdb.conn.execute(SEED.encode(), params)
    await mdb.conn.execute(RUNS.encode(), params)
    await mdb.conn.execute(
        "INSERT INTO jobs (kind, payload, idempotency_key, state, attempts, run_after, "
        "created_at, updated_at) SELECT 'pipeline-' || (mod(g, 3)), "
        "jsonb_build_object('source_id', '1', 'run_id', gen_random_uuid()::text), "
        "'pipeline:x:' || g, 'succeeded', 1, %s, %s, %s FROM generate_series(1, 5000) g",
        (OLD, OLD, OLD),
    )
    await mdb.conn.execute("ANALYZE jobs")
    await mdb.conn.execute("ANALYZE sync_runs")
    return mdb


def nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    found = [plan]
    for child in plan.get("Plans", []):
        found.extend(nodes(child))
    return found


async def plan(db: Db, query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    cursor = await db.conn.execute(("EXPLAIN (FORMAT JSON) " + query).encode(), params)
    row = await cursor.fetchone()
    assert row is not None
    return nodes(row[0][0]["Plan"])


def tops(found: list[dict[str, Any]]) -> list[str]:
    return [
        f"{n['Node Type']}"
        + (f" {n['Relation Name']}" if "Relation Name" in n else "")
        + (f" ({n['Index Name']})" if "Index Name" in n else "")
        for n in found
    ][:6]


def assert_no_seq_scan(found: list[dict[str, Any]]) -> None:
    seq = [
        n
        for n in found
        if n["Node Type"] == "Seq Scan" and n.get("Relation Name") in ("jobs", "sync_runs")
    ]
    assert seq == [], [(n["Relation Name"], n.get("Filter"), n.get("Subplan Name")) for n in seq]


LEASE = {"owner": "w", "now": NOW, "until": NOW + HOUR, "error": "x"}


@pytest.mark.parametrize("kinds", [None, ["sync", "reconcile"]])
async def test_lease_and_bury_use_indexes(big: Db, kinds: list[str] | None) -> None:
    params = {**LEASE, "kinds": kinds}
    for query in (jobs._BURY, jobs._LEASE):
        found = await plan(big, query, params)
        assert_no_seq_scan(found)
        print("PLAN", "bury" if query is jobs._BURY else "lease", kinds, tops(found))


@pytest.mark.parametrize("kinds", [None, ["sync"]])
async def test_the_lease_of_one_source_one_job_uses_indexes(
    big: Db, kinds: list[str] | None
) -> None:
    """M12-51 criterion 8: the queue is read in order through ``jobs_due_idx``, the running jobs
    and the overdue reconciles through an index too."""
    # Every seeded source has an overdue reconcile, so its syncs are held; this one has none.
    await jobs.enqueue(big.conn, "sync", {"source_id": "free"}, "free", clock=lambda: NOW - HOUR)
    params = {**LEASE, "kinds": kinds, "overdue": NOW - HOUR}
    found = await plan(big, jobs._LEASE_PER_SOURCE, params)
    assert_no_seq_scan(found)
    assert "jobs_due_idx" in [n.get("Index Name") for n in found]
    print("PLAN lease per source", kinds, [n.get("Index Name") for n in found])
    started = time.perf_counter()
    job = await jobs.lease(big.conn, "w", kinds, 60, clock=lambda: NOW, per_source=True)
    elapsed = time.perf_counter() - started
    print(f"LEASE per source {elapsed * 1000:.1f} ms")
    assert job is not None
    assert elapsed < 2


async def test_heartbeat_uses_the_primary_key(big: Db) -> None:
    job_id = await big.one("SELECT id FROM jobs WHERE state = 'running' LIMIT 1")
    query = (
        "UPDATE jobs SET lease_until = greatest(lease_until, %(until)s), updated_at = %(now)s "
        f"WHERE {jobs._HOLDER}"
    )
    found = await plan(big, query, {**LEASE, "id": job_id, "attempts": 1})
    assert_no_seq_scan(found)


async def test_the_purge_pick_and_the_newest_job_probe_use_indexes(big: Db) -> None:
    """Mutation: drop ``jobs_finished_idx``."""
    found = await plan(big, job_retention.PICK, job_retention.params(NOW, Settings()))
    assert_no_seq_scan(found)
    print("PLAN purge", tops(found))
    probe = (
        "SELECT 1 FROM jobs n WHERE n.kind = %(kind)s AND n.payload->>'source_id' = %(source)s "
        "AND n.run_after > %(after)s"
    )
    found = await plan(big, probe, {"kind": "sync", "source": "7", "after": OLD})
    assert_no_seq_scan(found)
    print("PLAN newest", tops(found))


async def test_the_sweep_read_uses_the_running_index(big: Db) -> None:
    params = {"live_after": NOW - HOUR, "unowned_before": unowned_started_before(NOW)}
    found = await plan(big, run_sweep._CANDIDATES, params)
    assert_no_seq_scan(found)
    print("PLAN sweep", tops(found))


async def test_the_scheduler_s_holds_read_the_live_jobs_through_an_index(big: Db) -> None:
    params = {"kinds": ["sync", "reconcile"], "now": NOW, "limited": "RateLimited"}
    found = await plan(big, scheduled_holds.HOLDERS, params)
    assert_no_seq_scan(found)
    print("PLAN holds", tops(found))


async def test_one_lease_call_at_this_size_is_fast(big: Db) -> None:
    started = time.perf_counter()
    job = await jobs.lease(big.conn, "w", ["sync"], 60, clock=lambda: NOW)
    elapsed = time.perf_counter() - started
    assert job is not None
    print(f"LEASE {elapsed * 1000:.1f} ms")
    assert elapsed < 2
    started = time.perf_counter()
    found = await job_retention.purge(big.conn, NOW, Settings())
    print(f"PURGE {found} rows in {(time.perf_counter() - started) * 1000:.0f} ms")
    assert found > 0
    assert isinstance(big.conn, psycopg.AsyncConnection)
