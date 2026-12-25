"""The pass note: ``coverage_sources`` as the sync and reconcile engine keep it (M10-10 criteria 4
to 9). Real PostgreSQL, the fake connector and store. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import coverage, ingest, reconcile
from brain.core.connector_api import Checkpoint, ConnectorError
from brain.core.content_store import ContentStoreUnavailable
from brain.core.migrate import upgrade
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, temporary_database
from tests.core.coverage_support import view
from tests.core.engine_support import Rig, make_job, make_rig
from tests.test_architecture import (
    GRANTS_POLICY,
    SRC_ROOT,
    build_tree,
    check_coverage_counts,
    more_than_a_name,
    texts,
)

pytestmark = pytest.mark.anyio

NEW_MIGRATION = "0018_coverage_sources.sql"


async def note(rig: Rig) -> bool | None:
    """The source's pass note: None when it has finished no pass."""
    found = await rig.rows(
        "SELECT partial FROM coverage_sources WHERE source_id = %s", rig.source_id
    )
    return None if not found else bool(found[0][0])


async def pass_flag(rig: Rig) -> bool:
    return bool(
        await rig.one(
            "SELECT pass_partial FROM sync_checkpoints WHERE source_id = %s", rig.source_id
        )
    )


def partial_at(rig: Rig, *positions: str | None) -> None:
    """The batches read from these checkpoints (None: the first) say they are partial."""

    async def mark(checkpoint: Checkpoint | None) -> None:
        value = None if checkpoint is None else checkpoint.value
        rig.connector.partial = value in positions

    rig.connector.hooks["changes"] = mark


def three(rig: Rig) -> None:
    """Three items served in three batches (the rig is made with ``page_size=1``)."""
    rig.connector.page_size = 1
    for ext in ("a", "b", "c"):
        rig.add(ext, f"v1 {ext}".encode())


# --- criterion 4: the migration ------------------------------------------------------------------


def _directory(tmp_path: Path, upto: str) -> Path:
    directory = tmp_path / "migrations"
    directory.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < upto:
            shutil.copy(path, directory / path.name)
    return directory


def test_the_back_fill_records_only_sources_with_a_succeeded_run(
    tmp_path: Path, empty_database_url: str
) -> None:
    upgrade(_directory(tmp_path, NEW_MIGRATION), empty_database_url)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    runs = {
        "both": [("succeeded", 1), ("succeeded", 3), ("failed", 5)],
        "failed": [("failed", 2)],
        "none": [],
        "running": [("running", 2)],
    }
    ids: dict[str, UUID] = {}
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        for name, found in runs.items():
            row = conn.execute(
                "INSERT INTO sources (name, connector_type) VALUES (%s, 'fake') RETURNING id",
                (name,),
            ).fetchone()
            assert row is not None
            ids[name] = row[0]
            for status, hours in found:
                at = base + timedelta(hours=hours)
                conn.execute(
                    "INSERT INTO sync_runs (source_id, kind, started_at, finished_at, status) "
                    "VALUES (%s, 'reconcile', %s, %s, %s)",
                    (row[0], at, None if status == "running" else at, status),
                )
            conn.execute(
                "INSERT INTO sync_checkpoints (source_id, updated_at) VALUES (%s, %s)",
                (row[0], base),
            )
    assert upgrade(MIGRATIONS, empty_database_url)[0] == NEW_MIGRATION.removesuffix(".sql")
    with psycopg.connect(empty_database_url) as conn:
        rows = conn.execute("SELECT source_id, partial, finished_at FROM coverage_sources")
        assert rows.fetchall() == [(ids["both"], False, base + timedelta(hours=3))]
        flags = conn.execute("SELECT DISTINCT pass_partial FROM sync_checkpoints")
        assert flags.fetchall() == [(False,)]
        comments = conn.execute(
            "SELECT count(*) FROM pg_description d JOIN pg_class c ON c.oid = d.objoid "
            "LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = d.objsubid "
            "WHERE (c.relname = 'coverage_sources') OR "
            "(c.relname = 'sync_checkpoints' AND a.attname = 'pass_partial')"
        )
        assert comments.fetchall() == [(5,)]  # the table, its three columns and pass_partial


# --- criterion 5: sync ---------------------------------------------------------------------------


async def test_a_partial_middle_batch_makes_the_pass_partial_until_the_next_one(rig: Rig) -> None:
    three(rig)
    assert await note(rig) is None
    partial_at(rig, "1")
    await rig.sync()
    assert rig.connector.checkpoints == [None, "1", "2"]
    assert await note(rig) is True
    assert await pass_flag(rig) is False
    rig.add("d", b"v1 d")
    partial_at(rig)
    await rig.sync()
    assert await note(rig) is False
    assert await pass_flag(rig) is False


async def test_a_partial_last_batch_alone_makes_the_pass_partial(rig: Rig) -> None:
    three(rig)
    partial_at(rig, "2")
    await rig.sync()
    assert await note(rig) is True


async def test_no_note_is_written_before_the_pass_ends(rig: Rig) -> None:
    three(rig)
    partial_at(rig, None)
    seen: list[tuple[bool | None, bool]] = []
    mark = rig.connector.hooks["changes"]

    async def look(checkpoint: Checkpoint | None) -> None:
        if checkpoint is not None:
            seen.append((await note(rig), await pass_flag(rig)))
        await mark(checkpoint)

    rig.connector.hooks["changes"] = look
    await rig.sync()
    assert seen == [(None, True), (None, True)]


async def test_a_resumed_pass_keeps_the_flag_of_the_committed_batches(rig: Rig) -> None:
    three(rig)
    partial_at(rig, None)
    mark = rig.connector.hooks["changes"]

    async def fail_second(checkpoint: Checkpoint | None) -> None:
        await mark(checkpoint)
        if checkpoint is not None:
            raise ConnectorError("the source went away")

    rig.connector.hooks["changes"] = fail_second
    job = make_job("sync", rig.source_id)
    with pytest.raises(ConnectorError):
        await ingest.sync(rig.env, job)
    assert (await rig.checkpoint(), await pass_flag(rig), await note(rig)) == ("1", True, None)
    partial_at(rig)
    await ingest.sync(rig.env, replace(job, attempts=2))
    assert await note(rig) is True
    assert await pass_flag(rig) is False


async def test_a_batch_that_rolls_back_leaves_the_flag(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    three(rig)
    partial_at(rig, "1")
    put = rig.store.put

    async def refuse_b(data: bytes, media_type: str) -> Any:
        if data == b"v1 b":
            raise ContentStoreUnavailable()
        return await put(data, media_type)

    monkeypatch.setattr(rig.store, "put", refuse_b)
    with pytest.raises(ContentStoreUnavailable):
        await rig.sync()
    assert (await rig.checkpoint(), await pass_flag(rig), await note(rig)) == ("1", False, None)


# --- criterion 6: reconcile ----------------------------------------------------------------------


async def test_reconcile_writes_the_discovery_s_flag(rig: Rig) -> None:
    rig.add("a")
    rig.connector.partial = True
    await rig.reconcile()
    assert await note(rig) is True
    rig.connector.partial = False
    await rig.reconcile()
    assert await note(rig) is False


async def test_reconcile_writes_the_note_under_the_checkpoint_lock(rig: Rig) -> None:
    await rig.reconcile()  # an empty source: the note is the only write that takes the lock
    rig.connector.partial = True
    async with await psycopg.AsyncConnection.connect(rig.url) as holder:
        await holder.execute(
            "SELECT 1 FROM sync_checkpoints WHERE source_id = %s FOR UPDATE", (rig.source_id,)
        )
        task = asyncio.create_task(rig.reconcile())
        done, _ = await asyncio.wait({task}, timeout=1)
        assert not done
        assert await note(rig) is False
        await holder.rollback()
    await asyncio.wait_for(task, 20)
    assert await note(rig) is True


async def test_the_note_is_written_inside_a_transaction_only(rig: Rig) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        with pytest.raises(coverage.CoverageError):
            await coverage.finish_pass(conn, rig.source_id, True, rig.clock())
    assert await note(rig) is None


async def test_a_failed_reconcile_writes_no_note(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    rig.add("a")

    async def fail_discovery() -> None:
        raise ConnectorError("the source went away")

    rig.connector.partial = True
    rig.connector.hooks["discovered"] = fail_discovery
    with pytest.raises(ConnectorError):
        await rig.reconcile()
    assert await note(rig) is None
    del rig.connector.hooks["discovered"]

    async def fail_write(*args: Any) -> None:
        raise RuntimeError("a write failed")

    with monkeypatch.context() as patch:
        patch.setattr(reconcile, "write_unit", fail_write)
        with pytest.raises(RuntimeError):
            await rig.reconcile()
    assert await note(rig) is None
    assert [run[1] for run in await rig.runs()] == ["failed", "failed"]


@pytest.mark.parametrize("pending", [True, False])
async def test_reconcile_leaves_the_sync_pass_s_flag(rig: Rig, pending: bool) -> None:
    three(rig)
    partial_at(rig, *([None] if pending else []))
    mark = rig.connector.hooks["changes"]

    async def stop(checkpoint: Checkpoint | None) -> None:
        await mark(checkpoint)
        if checkpoint is not None:
            raise ConnectorError("the source went away")

    rig.connector.hooks["changes"] = stop
    with pytest.raises(ConnectorError):
        await rig.sync()
    rig.connector.partial = not pending
    await rig.reconcile()
    assert await pass_flag(rig) is pending
    assert await note(rig) is (not pending)


# --- criterion 7: the latest finished pass -------------------------------------------------------


async def test_a_complete_reconcile_after_a_partial_sync_clears_the_note(rig: Rig) -> None:
    rig.add("a")
    rig.connector.partial = True
    await rig.sync()
    assert await note(rig) is True
    rig.connector.partial = False
    await rig.reconcile()
    assert await note(rig) is False


async def test_a_partial_reconcile_after_a_complete_sync_sets_the_note(rig: Rig) -> None:
    rig.add("a")
    await rig.sync()
    assert await note(rig) is False
    rig.connector.partial = True
    await rig.reconcile()
    assert await note(rig) is True


# --- criterion 8: one writer, kept from callers --------------------------------------------------


def test_the_table_is_named_only_by_the_coverage_module() -> None:
    named = {
        path.relative_to(SRC_ROOT).as_posix()
        for path in SRC_ROOT.rglob("*.py")
        if "coverage_sources" in path.read_text()
    }
    others = {p for p in named if not p.startswith(("permissions/", "testing/"))}
    # The rights of the database roles name every table (M12-36): as a bare name, never in a query.
    assert others == {"core/coverage.py", "operations/database_grants_tables_policy.py"}
    for each in GRANTS_POLICY:
        rights = SRC_ROOT.joinpath(*each).read_bytes()
        assert more_than_a_name(texts(rights).folded, "coverage_sources") == []


def test_the_coverage_rule_keeps_the_table_from_the_api(tmp_path: Path) -> None:
    root = build_tree(tmp_path, {"api/a.py": "Q = 'SELECT partial FROM coverage_sources'\n"})
    assert [v.rule for v in check_coverage_counts(root)] == ["coverage-counts"]


# --- criterion 9: no other effect ----------------------------------------------------------------


async def _outcome(rig: Rig, partial: bool) -> tuple[Any, ...]:
    rig.connector.partial = partial
    three(rig)
    await rig.sync()
    rig.backend.delete("a")
    rig.backend.change("b", b"v2 b")
    rig.add("d", b"v1 d")
    await rig.reconcile()
    rig.backend.rename("c", "docs/moved/c.txt")
    await rig.sync()
    assert await note(rig) is partial
    catalog = await rig.rows(
        "SELECT a.external_id, a.path, a.deleted_at IS NOT NULL, r.source_revision, "
        "r.crawl_status, c.state, c.reason FROM assets a "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id "
        "LEFT JOIN coverage_items c ON c.asset_id = a.id "
        "WHERE a.source_id = %s ORDER BY a.external_id",
        rig.source_id,
    )
    assert [row[0] for row in catalog if row[2]] == ["a"]
    return catalog, await view(rig), await rig.runs()


async def test_the_flag_changes_nothing_but_the_note(rig: Rig) -> None:
    with temporary_database(services.database_url()) as url:
        async with make_rig(url) as other:
            assert await _outcome(rig, False) == await _outcome(other, True)
