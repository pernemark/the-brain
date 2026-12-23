"""Job time and fetched bytes on ``GET /metrics`` (M12-21 criteria 11 to 15). Real PostgreSQL;
synthetic rows.
"""

from __future__ import annotations

import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.operations import cost_metrics as cost
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, temporary_database
from tests.operations.exposition_grammar import parse
from tests.operations.support import (
    NOW,
    UNAVAILABLE_BODY,
    AConn,
    CountingConnections,
    build,
    operator,
    source,
)
from tests.operations.test_catalog_metrics import exported
from tests.operations.test_scrape_cost import nodes, seed

pytestmark = pytest.mark.anyio

WINDOW = timedelta(seconds=86_400)
FAMILY_NAMES = {family.name for family in cost.FAMILIES}


async def runs_of(conn: AConn, source_id: UUID, kind: str, ago: timedelta, bytes_: int) -> None:
    status = "failed" if ago.total_seconds() % 2 else "succeeded"
    await conn.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status, fetched_bytes)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (source_id, kind, NOW - ago, NOW - ago, status, bytes_),
    )


async def test_every_value_equals_the_seeded_rows(db_url: str, aconn: AConn) -> None:
    web = await source(aconn, "web", "synthetic-a")
    off = await source(aconn, "files", "synthetic-off", enabled=False)
    gone = await source(aconn, "files", "synthetic-gone", enabled=False)
    for src in (web, off, gone):
        for kind, outcome, attempts, seconds in (
            ("sync", "succeeded", 3, 12.5),
            ("sync", "failed", 1, 0.25),
            ("extract", "succeeded", 7, 0.0),
        ):
            await aconn.execute(
                "INSERT INTO job_costs VALUES (%s, %s, %s, %s, %s)",
                (src, kind, outcome, attempts, seconds),
            )
        await runs_of(aconn, src, "incremental", timedelta(hours=1), 10)
        await runs_of(aconn, src, "incremental", timedelta(seconds=7201), 5)  # failed counts
        await runs_of(aconn, src, "reconcile", WINDOW, 3)  # at the edge
        await runs_of(aconn, src, "backfill", WINDOW + timedelta(seconds=1), 1000)
    await aconn.execute("UPDATE sources SET removed_at = %s WHERE id = %s", (NOW, gone))
    await operator(aconn)
    harness = build(db_url)
    response = await harness.get(harness.token())
    assert response.status_code == 200
    expected: dict[tuple[str, frozenset[tuple[str, str]]], float] = {}
    for src, connector in ((web, "web"), (off, "files")):
        base = {"source_id": str(src), "connector_type": connector}
        for kind, state, attempts, seconds in (
            ("sync", "succeeded", 3, 12.5),
            ("sync", "failed", 1, 0.25),
            ("extract", "succeeded", 7, 0.0),
        ):
            found = frozenset({**base, "kind": kind, "state": state}.items())
            expected[(cost.ATTEMPTS, found)] = attempts
            expected[(cost.SECONDS, found)] = seconds
        for kind, total in (("incremental", 15), ("reconcile", 3)):
            expected[(cost.FETCHED, frozenset({**base, "kind": kind}.items()))] = total
    values = {k: v for k, v in exported(response.text).items() if k[0] in FAMILY_NAMES}
    assert values == expected
    families = parse(response.text)
    assert families[cost.ATTEMPTS].type == "counter"
    assert families[cost.SECONDS].type == "counter"
    assert families[cost.FETCHED].type == "gauge"
    assert "run kind" in families[cost.FETCHED].help


async def test_the_bytes_query_does_not_scan_sync_runs(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    await seed(aconn)  # 200 sources and 200 000 runs, all older than the window
    await aconn.execute(
        "INSERT INTO job_costs SELECT s.id, 'kind-' || k, o, 1, 1 FROM sources s,"
        " generate_series(1, 10) k, unnest(ARRAY['succeeded','failed']) o"
    )
    await aconn.execute("ANALYZE job_costs")
    cursor = await aconn.execute(
        b"EXPLAIN (FORMAT JSON) " + cost.BYTES_QUERY.encode(), {"since": NOW - WINDOW}
    )
    row = await cursor.fetchone()
    assert row is not None
    plan = row[0] if isinstance(row[0], list) else json.loads(row[0])
    read = [n for n in nodes(plan[0]["Plan"]) if n.get("Relation Name") == "sync_runs"]
    assert read  # the control
    assert not [n for n in read if n["Node Type"] == "Seq Scan"], json.dumps(plan)
    await operator(aconn)
    harness = build(db_url)
    started = time.monotonic()
    response = await harness.get(harness.token())
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert response.text.count(f"{cost.ATTEMPTS}{{") == 4000
    assert elapsed < 10
    with capsys.disabled():
        print(f"\nM12-21 scrape of 200 sources, 200 000 old runs, 4 000 totals: {elapsed:.3f} s")


class Faulty:
    """Delegates to a connection; a query that holds ``part`` fails in the database."""

    def __init__(self, inner: Any, part: str) -> None:
        self._inner = inner
        self._part = part

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if self._part in str(query):
            await self._inner.execute("SELECT 1 / 0")
        return await self._inner.execute(query, params)


@pytest.mark.parametrize("part", ["FROM job_costs", "sum(fetched_bytes)"])
async def test_an_error_in_a_new_query_is_the_fixed_503(
    db_url: str, aconn: AConn, part: str
) -> None:
    await source(aconn, "web", "synthetic-a")
    await operator(aconn)
    wrap = CountingConnections(db_url, wrap=lambda conn: Faulty(conn, part))
    harness = build(db_url, connections=wrap)
    response = await harness.get(harness.token())
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)


def test_the_migration_applies_to_an_empty_and_a_used_database(tmp_path: Path) -> None:
    files = sorted(MIGRATIONS.glob("*.sql"))
    new = next(n for n, path in enumerate(files) if path.name.endswith("_job_costs.sql"))
    for path in files[:new]:
        (tmp_path / path.name).write_bytes(path.read_bytes())
    with temporary_database(services.database_url(), migrate=False) as url:
        upgrade(tmp_path, url)
        with psycopg.connect(url, autocommit=True) as conn:
            src = conn.execute(
                "INSERT INTO sources (connector_type, name) VALUES ('web', 's') RETURNING id"
            ).fetchone()
            assert src is not None
            conn.execute(
                "INSERT INTO sync_runs (source_id, kind, started_at) VALUES (%s, 'backfill', %s)",
                (src[0], NOW),
            )
            upgrade(MIGRATIONS, url)
            assert conn.execute("SELECT fetched_bytes FROM sync_runs").fetchone() == (0,)
            refused = (
                "UPDATE sync_runs SET fetched_bytes = -1",
                f"INSERT INTO job_costs VALUES ('{src[0]}', 'sync', 'dead', 1, 1)",
                f"INSERT INTO job_costs VALUES ('{src[0]}', 'sync', 'failed', -1, 1)",
                f"INSERT INTO job_costs VALUES ('{src[0]}', 'sync', 'failed', 1, -1)",
            )
            for statement in refused:
                with pytest.raises(psycopg.errors.CheckViolation):
                    conn.execute(statement.encode())
