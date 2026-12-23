"""The cost of the ingestion queries (M12-2 criterion 8, decision 6). Real PostgreSQL.

200 sources, 200 000 runs outside the window and 200 000 jobs, seeded with ``generate_series``,
plus a day of hourly runs per source, some of whose index jobs are dead: no query reads
``sync_runs`` or ``jobs`` by a sequential scan. The scrape's time is printed.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest

from brain.operations import ingestion_metrics as im
from tests.operations.support import NOW, AConn, build, operator
from tests.operations.test_scrape_cost import nodes, seed

pytestmark = pytest.mark.anyio


async def jobs_of(conn: AConn, kind: str, where: str, state: str = "'succeeded'") -> None:
    await conn.execute(
        f"INSERT INTO jobs (kind, payload, idempotency_key, state, run_after,"
        f" created_at, updated_at)"
        f" SELECT '{kind}', jsonb_build_object('source_id', r.source_id, 'run_id', r.id),"
        f" 'pipeline:{kind}:' || r.id, {state}, r.started_at, r.started_at,"
        f" r.started_at + interval '5 minutes' FROM sync_runs r WHERE {where}".encode(),
        {"now": NOW},
    )


async def seed_all(conn: AConn) -> None:
    await seed(conn)  # 200 sources and 200 000 runs, all older than the window
    old = (
        "r.id IN (SELECT id FROM sync_runs WHERE status = 'succeeded' ORDER BY started_at DESC"
        " LIMIT 100000)"
    )
    await jobs_of(conn, "extract", old)
    await jobs_of(conn, "index", old)
    await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status)"
        " SELECT s.id, 'incremental', %(now)s - make_interval(hours => g),"
        " %(now)s - make_interval(hours => g) + interval '1 minute', 'succeeded'"
        " FROM sources s, generate_series(1, 23) g",
        {"now": NOW},
    )
    new = "r.started_at > %(now)s - interval '24 hours'"
    dead = "CASE WHEN r.started_at > %(now)s - interval '3 hours' THEN 'dead' ELSE 'succeeded' END"
    await jobs_of(conn, "extract", new)
    await jobs_of(conn, "index", new, dead)
    await jobs_of(conn, "code_index", new)
    await conn.execute("ANALYZE sync_runs")
    await conn.execute("ANALYZE jobs")


async def test_no_query_scans_sync_runs_or_jobs(db_url: str, aconn: AConn) -> None:
    await seed_all(aconn)
    found = await (await aconn.execute("SELECT count(*) FROM jobs")).fetchone()
    assert found is not None
    assert found[0] >= 200_000
    ids = await (await aconn.execute("SELECT id FROM sources")).fetchall()
    params = im.query_params(NOW - timedelta(seconds=86_400), [row[0] for row in ids])
    for query in im.QUERIES:
        cursor = await aconn.execute(b"EXPLAIN (FORMAT JSON) " + query.encode(), params)
        row = await cursor.fetchone()
        assert row is not None
        plan = row[0] if isinstance(row[0], list) else json.loads(row[0])
        read = [
            n for n in nodes(plan[0]["Plan"]) if n.get("Relation Name") in ("sync_runs", "jobs")
        ]
        assert read, query  # the control
        assert not [n for n in read if n["Node Type"] == "Seq Scan"], (query, json.dumps(plan))


async def test_a_scrape_with_the_ingestion_values_is_fast_enough(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed_all(aconn)
    await operator(aconn)
    harness = build(db_url)
    started = time.monotonic()
    response = await harness.get(harness.token())
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 10
    for name in (im.OBSERVED, im.LAG, im.WAITING):
        assert f"{name}{{" in response.text
    with capsys.disabled():
        print(f"\nM12-2 scrape of 200 sources, 200 000 old runs and jobs: {elapsed:.3f} s")
