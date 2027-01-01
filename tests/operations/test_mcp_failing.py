"""``list_sources`` says which sources fail (``docs/work/M13-43.md``): the last reconcile beside the
last sync, as the route has them. Real PostgreSQL, through ``POST /mcp``, synthetic data."""

from __future__ import annotations

import json
from datetime import timedelta
from itertools import product
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import brain
from tests.operations.console_support import LIST, add
from tests.operations.mcp_support import Server, identities, serving
from tests.operations.support import NOW, AConn, run

pytestmark = pytest.mark.anyio

SYNC, RECONCILE = "last_sync", "last_reconcile"
ROW = {
    *("id", "name", "connector_type", "state", "credential_state", "unconfirmed"),
    *(SYNC, "last_sync_success_at", RECONCILE, "last_reconcile_success_at"),
}
CASES = ("none", "running", "succeeded", "failed")
KINDS = (SYNC, RECONCILE)


async def a_run(conn: AConn, source: UUID, kind: str, status: str, hours: int = 0) -> None:
    """A run as the engine leaves one: a class name only after a failure, beside its counts."""
    counts: dict[str, Any] = {"seen": 3}
    if status == "failed":
        counts["error_class"] = "FetchFailed"
    await run(conn, source, kind, status, NOW + timedelta(hours=hours), counts=counts)


async def listed(server: Server) -> dict[str, dict[str, Any]]:
    told = await server.call("list_sources")
    assert not told.error, told.text
    return {each["name"]: each for each in json.loads(told.text)["sources"]}


async def test_a_reconcile_that_fails_is_in_the_row(db_url: str, aconn: AConn) -> None:
    """Criterion 1: the sync succeeds, and the reconcile fails after one that succeeded."""
    await identities(aconn)
    source = await add(aconn, "share")
    await a_run(aconn, source, "incremental", "succeeded")
    await a_run(aconn, source, "reconcile", "succeeded", 1)
    await a_run(aconn, source, "reconcile", "failed", 2)
    async with serving(db_url) as server:
        found = (await listed(server))["share"]
    assert found[SYNC]["error_class"] is None
    assert found[RECONCILE]["error_class"] == "FetchFailed"
    assert found["last_reconcile_success_at"] == "2026-06-01T13:01:00.000000Z"


def page_failing(source: dict[str, Any]) -> bool:
    """``failing`` of the page, on an answer of ``GET /api/sources``."""
    return any(run is not None and run["status"] == "failed" for run in map(source.get, KINDS))


def text_failing(row: dict[str, Any]) -> bool:
    """The rule of the tool's text, on a row of ``list_sources``."""
    return any(run is not None and run["error_class"] is not None for run in map(row.get, KINDS))


def test_the_rule_of_the_page_is_the_one_that_is_compared_here() -> None:
    script = Path(brain.__file__).parent / "console" / "static" / "source_text.js"
    text = script.read_text(encoding="utf-8")
    assert 'run !== undefined && run.status === "failed";' in text
    assert "failed(source.last_sync) || failed(source.last_reconcile);" in text


async def test_each_run_is_the_routes_and_both_rules_agree(db_url: str, aconn: AConn) -> None:
    """Criteria 2 and 3: every case of the one kind beside every case of the other."""
    await identities(aconn)
    for sync, reconcile in product(CASES, CASES):
        source = await add(aconn, f"{sync} {reconcile}")
        for kind, status in (("incremental", sync), ("reconcile", reconcile)):
            if status != "none":
                await a_run(aconn, source, kind, status)
    async with serving(db_url) as server:
        route = (await server.console.get(LIST)).json()["sources"]
        rows = await listed(server)
    assert len(rows) == len(route) == len(CASES) ** 2
    for each in route:
        row = rows[each["name"]]
        assert set(row) == ROW
        for kind, status in zip(KINDS, each["name"].split(), strict=True):
            shown = each[kind]
            assert (shown is None) == (status == "none")
            assert row[kind] == (
                shown and {key: shown[key] for key in ("finished_at", "error_class")}
            )
            assert row[f"{kind}_success_at"] == each[f"{kind}_success_at"]
            assert (row[f"{kind}_success_at"] is None) == (status != "succeeded")
        assert text_failing(row) == page_failing(each) == ("failed" in each["name"])
