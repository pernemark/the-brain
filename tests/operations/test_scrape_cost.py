"""The cost of a scrape (M12-1 criterion 9, decision 7). Real PostgreSQL.

200 sources and 200 000 ``sync_runs`` rows outside the window, seeded with ``generate_series``:
the plan of each run query reads ``sync_runs`` through its own index, never by a sequential scan,
and a scrape under the default settings takes less than the operator timeout (the time is
printed).
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from typing import Any

import pytest

from brain.operations import catalog_metrics as cm
from tests.operations.support import NOW, AConn, build, operator

pytestmark = pytest.mark.anyio

# The index each query of ``cm.RUN_QUERIES`` reads: the window, then the last success of a kind.
INDEXES = ("sync_runs_source_idx", "sync_runs_source_kind_idx")


async def seed(conn: AConn) -> None:
    await conn.execute(
        "INSERT INTO sources (connector_type, name)"
        " SELECT CASE WHEN g % 2 = 0 THEN 'web' ELSE 'files' END, 'synthetic-' || g"
        " FROM generate_series(1, 200) g"
    )
    # 1 000 runs per source, all started before the window (the oldest 1 000 hours ago).
    await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status, counts)"
        " SELECT s.id, (ARRAY['backfill','incremental','reconcile'])[1 + g %% 3],"
        " %(now)s - make_interval(hours => 25 + g), %(now)s - make_interval(hours => 24 + g),"
        " CASE WHEN g %% 4 = 0 THEN 'failed' ELSE 'succeeded' END, '{}'"
        " FROM sources s, generate_series(1, 1000) g",
        {"now": NOW},
    )
    await conn.execute("ANALYZE sources")
    await conn.execute("ANALYZE sync_runs")


def nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    found = [plan]
    for child in plan.get("Plans", []):
        found.extend(nodes(child))
    return found


async def test_run_queries_never_scan_sync_runs_sequentially(db_url: str, aconn: AConn) -> None:
    await seed(aconn)
    count = await (await aconn.execute("SELECT count(*) FROM sync_runs")).fetchone()
    assert count == (200_000,)
    params = {
        "since": NOW - timedelta(seconds=86_400),
        "abandoned": cm.ABANDONED,
        "kinds": list(cm.RUN_KINDS),
    }
    for query, index in zip(cm.RUN_QUERIES, INDEXES, strict=True):
        cursor = await aconn.execute("EXPLAIN (FORMAT JSON) " + query, params)
        row = await cursor.fetchone()
        assert row is not None
        plan = row[0] if isinstance(row[0], list) else json.loads(row[0])
        scans = nodes(plan[0]["Plan"])
        on_runs = [n for n in scans if n.get("Relation Name") == "sync_runs"]
        assert on_runs, query  # the control: the query reads sync_runs
        assert not [n for n in on_runs if n["Node Type"] == "Seq Scan"], query
        assert {n.get("Index Name") for n in on_runs} == {index}


async def test_a_scrape_takes_less_than_the_operator_timeout(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed(aconn)
    await operator(aconn)
    harness = build(db_url)
    started = time.monotonic()
    response = await harness.get(harness.token())
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert elapsed < 10
    assert response.text.count("brain_sync_run_last_success_timestamp_seconds{") == 600
    with capsys.disabled():
        print(f"\nM12-1 scrape of 200 sources and 200 000 runs: {elapsed:.3f} s")
