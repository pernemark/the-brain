"""The cost of ``source_overview`` with 200 sources and 200 000 runs (M13-4 criterion 9): no
sequential scan of ``sync_runs``, and as many queries for one source as for 200. Real PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from brain.core.catalog import source_overview
from brain.core.catalog.source_overview import overview, recent_runs
from tests.core.catalog.removal_support import AConn, one, open_connections

pytestmark = pytest.mark.anyio
SOURCES = (
    "INSERT INTO sources (name, connector_type) "
    "SELECT 's' || g, 'fake' FROM generate_series(%s::int, %s::int) g"
)
# Source s1 has 100 000 of the runs. Only the even sources have a reconcile, so s1 has none.
RUNS = (
    "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status) "
    "SELECT s.id, CASE WHEN g / 200 %% 10 = 0 AND s.n %% 2 = 0 THEN 'reconcile' "
    "ELSE 'incremental' END, "
    "now() - g * interval '1 minute', now(), CASE WHEN g %% 5 = 0 THEN 'failed' ELSE 'succeeded' "
    "END FROM generate_series(1, 200000) g "
    "JOIN (SELECT id, substr(name, 2)::int AS n FROM sources) s "
    "ON s.n = CASE WHEN g <= 100000 THEN 1 ELSE 1 + g %% 200 END"
)
INDEX = "sync_runs_source_kind_idx"


@pytest.fixture
async def conn(own_database_url: str) -> AsyncIterator[AConn]:
    async with open_connections(own_database_url, 1) as (opened,):
        yield opened


def nodes(plan: Any) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", ()):
        yield from nodes(child)


async def reads_of_runs(conn: AConn, query: str, params: Any) -> list[tuple[str, str | None]]:
    """(node type, index) of every node of the plan that reads ``sync_runs``."""
    cursor = await conn.execute(f"EXPLAIN (FORMAT JSON) {query}".encode(), params)
    ((found,),) = await cursor.fetchall()
    return [
        (node["Node Type"], node.get("Index Name"))
        for node in nodes(found[0]["Plan"])
        if node.get("Relation Name") == "sync_runs"
        or str(node.get("Index Name", "")).startswith("sync_runs")
    ]


async def test_no_run_query_scans_the_table(conn: AConn) -> None:
    await conn.execute(SOURCES.encode(), (1, 200))
    await conn.execute(RUNS.encode(), ())
    await conn.execute("ANALYZE sources")
    await conn.execute("ANALYZE sync_runs")
    assert await one(conn, "SELECT count(*) FROM sync_runs") == (200_000,)
    (some_id,) = await one(conn, "SELECT id FROM sources WHERE name = 's2'")
    for include_removed, source_id in ((False, None), (True, None), (True, some_id)):
        wanted = {"removed": include_removed, "id": source_id}
        reads = await reads_of_runs(conn, source_overview._LATEST, wanted)
        assert reads == [("Index Scan", INDEX)] * 2  # the latest, and the latest successful one
    for number in (1, 2):  # without any reconcile, and with some
        (source_id,) = await one(conn, "SELECT id FROM sources WHERE name = %s", f"s{number}")
        reads = await reads_of_runs(conn, source_overview._RECENT, (source_id, 100))
        assert [node for node, _ in reads] == ["Index Scan"]
        assert len(await recent_runs(conn, source_id, 100)) == 100
    found = {row.name: row for row in await overview(conn, settings_named=None)}
    assert len(found) == 200
    assert found["s1"].last_reconcile is None
    assert found["s2"].last_reconcile is not None


async def test_the_number_of_queries_does_not_grow_with_the_sources(
    conn: AConn, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: list[object] = []
    execute = conn.execute

    async def counted(query: Any, *args: Any, **kwargs: Any) -> Any:
        made.append(query)
        return await execute(query, *args, **kwargs)

    async def queries() -> int:
        made.clear()
        await overview(conn, settings_named=None)
        return len(made)

    await execute(SOURCES.encode(), (1, 1))
    monkeypatch.setattr(conn, "execute", counted)
    first = await queries()
    await execute(SOURCES.encode(), (2, 50))
    assert await queries() == first == 3
