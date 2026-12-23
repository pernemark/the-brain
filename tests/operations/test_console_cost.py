"""The cost of the list (M13-5 criterion 14): 200 sources, each with an entered credential, and
200 000 runs. Real PostgreSQL and a real directory."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from brain.core.secret_refs import Secret
from brain.core.source_secrets import store
from tests.operations.console_support import ActiveConnections, build_console, directories, own
from tests.operations.support import AConn, operator, settings
from tests.operations.test_scrape_cost import nodes, seed

pytestmark = pytest.mark.anyio


class Counted:
    """Keeps every statement and its parameters."""

    def __init__(self, inner: AConn, made: list[tuple[Any, Any]]) -> None:
        self._inner, self._made = inner, made

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        self._made.append((query, params))
        return await self._inner.execute(query, params)


async def test_the_list_costs_the_same_reads_for_one_source_and_for_two_hundred(
    db_url: str,
    aconn: AConn,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    made: list[tuple[Any, Any]] = []
    connections = ActiveConnections(db_url, wrap=lambda conn: Counted(conn, made))
    console = build_console(db_url, connections=connections, **changes)
    await console.list()
    without = len(made)
    await seed(aconn)
    await aconn.execute(
        "UPDATE sources SET config = jsonb_build_object("
        "'token_ref', 'ui.' || replace(id::text, '-', '') || '.token')"
    )
    rows = await (await aconn.execute("SELECT id FROM sources")).fetchall()
    for (source_id,) in rows:
        store(settings(**changes), source_id, "token", Secret("synthetic-value"))
        assert own(source_id) in os.listdir(changes["source_secrets_dir"])
    listings: list[Any] = []
    real = os.listdir

    def counted(path: Any = ".") -> Any:
        if isinstance(path, int):
            listings.append(path)
        return real(path)

    monkeypatch.setattr(os, "listdir", counted)
    made.clear()
    started = time.monotonic()
    found = await console.list()
    elapsed = time.monotonic() - started
    assert len(found["sources"]) == 200
    assert {each["credential_state"] for each in found["sources"]} == {"unapproved"}  # all stored
    assert len(made) == without
    assert len(listings) == 1
    assert elapsed < 5  # half of the operator timeout; the measured time is printed
    on_runs = []
    for query, params in made:
        if "sync_runs" not in str(query):
            continue
        row = await (await aconn.execute("EXPLAIN (FORMAT JSON) " + query, params)).fetchone()
        assert row is not None
        plan = row[0] if isinstance(row[0], list) else json.loads(row[0])
        on_runs += [n for n in nodes(plan[0]["Plan"]) if n.get("Relation Name") == "sync_runs"]
    assert on_runs  # the control
    assert not [n for n in on_runs if n["Node Type"] == "Seq Scan"]
    with capsys.disabled():
        print(f"\nM13-5 list of 200 sources and 200 000 runs: {elapsed:.3f} s")
