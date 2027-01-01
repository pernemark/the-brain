"""``python -m brain.operations.gaps``: untrusted text, what never leaves, the exit codes, the entry
point and the cost (M12-3 criteria 8, 10 and 11). Synthetic data only; real PostgreSQL."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.core.catalog import source_overview, source_removal, sources
from brain.operations import gap_reads, gaps
from tests.core.engine_support import make_rig
from tests.operations.gap_support import (
    AConn,
    Item,
    collection,
    counted,
    expected,
    extract,
    index,
    items,
    name_of,
    report,
    run,
    seed,
)
from tests.worker.support import restored_logging

pytestmark = pytest.mark.anyio
REPO = Path(__file__).resolve().parents[2]
CANARY = "LEAK-CANARY"
HOSTILE = "\x1b[2J a\nsource: forged\tb\u202e\u2066\\"


@pytest.fixture(autouse=True)
def _logging() -> Iterator[None]:
    with restored_logging():
        yield


async def test_nothing_of_an_item_leaves(
    db_url: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("BRAIN_LOG_LEVEL", "DEBUG")
    caplog.set_level(logging.DEBUG)
    wanted = [
        *items("A", indexed=1, denied=1, failed=1),
        Item(f"{CANARY}-ext", "A", "indexed"),
        Item(f"{CANARY}-skipped", "A", "skipped", f"{CANARY}-reason"),
    ]
    async with make_rig(db_url) as rig:
        await seed(rig, wanted, {"A": "First"})
        await extract(rig)
        await rig.rows("UPDATE assets SET title = %s, path = %s || id", *(f"{CANARY}-t",) * 2)
        await rig.rows("UPDATE sources SET config = %s", json.dumps({"url": f"{CANARY}-config"}))
        await rig.rows(
            "WITH made AS (INSERT INTO permission_evidence (asset_id, status, principals, read_at)"
            " SELECT id, 'known', ARRAY[%s], now() FROM assets RETURNING id, asset_id) "
            "UPDATE assets a SET current_evidence_id = m.id FROM made m WHERE m.asset_id = a.id",
            f"fake:group/{CANARY}",
        )
        await rig.rows(
            "INSERT INTO jobs (kind, payload, idempotency_key, state, run_after, created_at, "
            "updated_at, last_error) VALUES ('sync', '{}', 'k', 'dead', now(), now(), now(), %s)",
            f"{CANARY}-error",
        )
        outputs = [
            await run(capsys, db_url, *argv)
            for argv in ((), ("--json",), ("--only-gaps",), ("nope",), (await name_of(rig),))
        ]
        with monkeypatch.context() as patched:

            async def fails(*_: Any, **__: Any) -> Any:
                raise RuntimeError(f"{CANARY}-exception")

            patched.setattr(gap_reads, "fetched_groups", fails)
            outputs.append(await run(capsys, db_url))
    assert [code for code, _, _ in outputs] == [0, 0, 0, 3, 0, 1]
    assert "First" in outputs[0][1]
    assert "exc_type" in outputs[-1][2]  # the control: records are captured
    for _, out, err in outputs:
        assert CANARY not in out + err
    for record in caplog.records:
        assert CANARY not in repr(record.__dict__) + record.getMessage()


async def test_untrusted_names_are_escaped(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, [Item("x", "id", "indexed")], {"id": "plain"})
        await rig.rows("UPDATE collections SET external_id = %s, name = %s", *(HOSTILE,) * 2)
        await rig.rows("UPDATE sources SET name = %s", HOSTILE)
        code, out, _ = await run(capsys, db_url)
        found = await report(capsys, db_url)
        assert code == 0
        assert not {"\x1b", "\u202e", "\u2066"} & set(out)
        lines = out.removesuffix("\n").split("\n")
        assert [line.split(":")[0] for line in lines] == [
            "source",
            "state",
            "last_pass",
            "partial",
            "last_sync_error",
            "last_reconcile_error",
            "collection",
            "gap",
            "gap",
        ]
        assert lines[6].count("\t") == 10  # eleven fields
        assert found[HOSTILE]["collections"][0]["name"] == HOSTILE
        assert found[HOSTILE]["collections"][0]["external_id"] == HOSTILE
        code, _, err = await run(capsys, db_url, "--x\x1b[2J\u202e")
        assert code == 2
        assert "\\x1b[2J\\u202e" in err
        assert "\x1b" not in err


async def test_the_lines(db_url: str, capsys: pytest.CaptureFixture[str]) -> None:
    async with make_rig(db_url) as rig:
        await seed(rig, items("A", indexed=1, denied=2), {"A": "First"})
        await rig.rows("UPDATE sources SET name = 'lines'")
        _, out, _ = await run(capsys, db_url, "lines")
        await rig.rows("INSERT INTO sources (name, connector_type) VALUES ('zero', 'fake')")
        _, both, _ = await run(capsys, db_url)
    lines = out.splitlines()
    assert lines[:2] == ["source: lines", "state: on"]
    assert lines[2].startswith("last_pass: 20")
    assert lines[3:] == [
        "partial: false",
        "last_sync_error: -",
        "last_reconcile_error: -",
        "collection: A\tname: First\tretired: false\tdiscovered: 0\tindexed: 1\tstale: 0\t"
        "denied: 2\tskipped: 0\tfailed: 0\ttotal: 3\twithout_state: 0",
        "reason: denied\tstate: denied\titems: 2",
        "gap: not_extracted\tcode: -\titems: 1",
        "gap: not_indexed\tcode: -\titems: 1",
    ]
    assert both.splitlines()[len(lines) :] == [
        "",
        "source: zero",
        "state: on",
        "last_pass: -",
        "partial: -",
        "last_sync_error: -",
        "last_reconcile_error: -",
    ]


async def test_only_gaps_and_removed_sources(
    db_url: str, aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    names = {"A": "First", "B": "Second", "C": "Third", "D": "Fourth"}
    wanted = [*items("A", indexed=1), *items("B", indexed=2), *items("C", indexed=1, discovered=1)]
    wanted += items("D", indexed=1)
    async with make_rig(db_url) as rig:
        await seed(rig, wanted, names)
        await extract(rig)
        for item in wanted:
            if item.ext != "B-indexed-1":
                await index(rig, item.ext)
        await rig.rows(
            "DELETE FROM coverage_items WHERE asset_id = %s", (await rig.asset("D-indexed-0"))[0]
        )
        name = await name_of(rig)
        whole = (await report(capsys, db_url))[name]
        gaps_only = (await report(capsys, db_url, "--only-gaps"))[name]
        assert {each["external_id"] for each in whole["collections"]} == set(names)
        # B: not indexed. C: discovered, not fetched. D: an item in no state.
        assert [each["external_id"] for each in gaps_only["collections"]] == [
            each["external_id"]
            for each in whole["collections"]
            if each["external_id"] in ("B", "C", "D")
        ]
        assert collection(whole, "B") == collection(gaps_only, "B")

        await source_removal.remove(aconn, rig.source_id)
        assert await report(capsys, db_url) == {}
        assert (await report(capsys, db_url, name))[name]["state"] == source_overview.REMOVED


def _environment(url: str, secrets: Path) -> dict[str, str]:
    parts = conninfo_to_dict(url)
    (secrets / "database_password").write_text(str(parts["password"]))
    return {
        "PATH": os.defpath,
        "PYTHONPATH": str(REPO / "src"),
        "BRAIN_SECRETS_DIR": str(secrets),
        "BRAIN_DATABASE_HOST": str(parts["host"]),
        "BRAIN_DATABASE_PORT": str(parts["port"]),
        "BRAIN_DATABASE_NAME": str(parts["dbname"]),
        "BRAIN_DATABASE_USER": str(parts["user"]),
    }


def _entry(env: dict[str, str], *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "brain.operations.gaps", *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_the_entry_point(db_url: str, tmp_path: Path) -> None:
    wanted = [*items("A", indexed=1, failed=2), *items("B", denied=1)]
    async with make_rig(db_url) as rig:
        await seed(rig, wanted, {"A": "First", "B": "Second"})
        await rig.rows("UPDATE sources SET name = 'Entry'")
    env = _environment(db_url, tmp_path)

    done = _entry(env, "--json")
    assert (done.returncode, done.stderr) == (0, "")
    assert counted(json.loads(done.stdout)["sources"][0]) == expected(wanted)
    done = _entry(env, "Entry", "--only-gaps", "--timeout-seconds", "120")
    assert done.returncode == 0
    assert done.stdout.startswith("source: Entry\n")
    assert _entry(env, "--help").returncode == 0

    for name in ("entry", "Entr", "Entry ", "nope"):
        done = _entry(env, name)
        assert (done.returncode, done.stdout) == (3, "refused: unknown source\n")
        assert name not in done.stderr.replace("operations", "")
    done = _entry(env, "nope", "--json")
    assert (done.returncode, done.stdout) == (3, '{"refused": "unknown source"}\n')
    for argv in (("a", "b"), ("--only",), *(("--timeout-seconds", n) for n in ("0", "121", "x"))):
        done = _entry(env, *argv)
        assert (done.returncode, done.stdout) == (2, "")

    failed = _entry(env | {"BRAIN_DATABASE_PORT": CANARY})  # a settings error shows no value
    assert (failed.returncode, failed.stdout) == (1, "")
    assert "gaps: the command failed" in failed.stderr
    assert CANARY not in failed.stderr
    (tmp_path / "database_password").write_text(f"wrong-{CANARY}")
    failed = _entry(env)
    assert (failed.returncode, failed.stdout) == (1, "")
    assert CANARY not in failed.stderr
    assert "Traceback" not in failed.stderr


class Counting:
    """A connection that keeps every statement it is given."""

    def __init__(self, conn: AConn) -> None:
        self._conn = conn
        self.statements: list[Any] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    async def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        self.statements.append(query)
        return await self._conn.execute(query, *args, **kwargs)


SEED = (
    "INSERT INTO collections (source_id, external_id, name) "
    "SELECT %(s)s, 'c' || g, 'n' || g FROM generate_series(0, 9) g",
    "INSERT INTO assets (source_id, collection_id, external_id, path) "
    "SELECT %(s)s, c.id, 'i' || g, 'p' || g FROM generate_series(1, %(n)s) g "
    "JOIN collections c ON c.source_id = %(s)s AND c.external_id = 'c' || g %% 10",
    "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
    "SELECT id, 'r', encode(sha256(external_id::bytea), 'hex'), 'fetched' FROM assets "
    "WHERE source_id = %(s)s",
    "UPDATE assets a SET current_revision_id = r.id FROM asset_revisions r "
    "WHERE r.asset_id = a.id AND a.source_id = %(s)s",
    "INSERT INTO coverage_items (asset_id, source_id, collection_id, state, reason, updated_at) "
    "SELECT id, source_id, collection_id, 'failed', 'Code' || (substr(external_id, 2)::int %% 70), "
    "now() FROM assets WHERE source_id = %(s)s",
    "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome) "
    "SELECT current_revision_id, id, 'none', 'no_extractor' FROM assets WHERE source_id = %(s)s",
    "INSERT INTO search_index_entries (asset_id, source_id, revision_id, meta_digest, "
    "terms_layout, index_name, chunks, indexed_at) SELECT id, source_id, current_revision_id, "
    "sha256(''), 'v1', 'synthetic', 1, now() FROM assets WHERE source_id = %(s)s",
)


async def test_the_cost_does_not_follow_the_items(
    aconn: AConn, capsys: pytest.CaptureFixture[str]
) -> None:
    made = {}
    for name, number in (("large", 100_000), ("small", 10)):
        made[name] = (await sources.upsert(aconn, name=name, connector_type="fake")).id
        for statement in SEED:
            await aconn.execute(statement.encode(), {"s": made[name], "n": number})
    for table in ("assets", "asset_revisions", "coverage_items", "revision_extractions"):
        await aconn.execute(f"ANALYZE {table}".encode())
    await aconn.execute("ANALYZE search_index_entries")

    asked = {}
    for name in made:
        conn: Any = Counting(aconn)
        started = time.monotonic()
        found = await gaps.report(conn, name, only_gaps=False, timeout_seconds=60)
        elapsed = time.monotonic() - started
        assert elapsed < 30
        assert (
            sum(each["failed"] for each in found[0]["collections"])
            == {
                "large": 100_000,
                "small": 10,
            }[name]
        )
        asked[name] = conn.statements
        with capsys.disabled():
            print(f"\nM12-3 report of {name}: {elapsed:.3f} s, {len(conn.statements)} statements")
    assert asked["large"] == asked["small"]
    assert aconn.info.transaction_status is psycopg.pq.TransactionStatus.IDLE
