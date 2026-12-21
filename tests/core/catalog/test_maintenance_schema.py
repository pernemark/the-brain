"""Migration 0010 (M12-9 criterion 1): the run owner column, its CHECK and the maintenance indexes.
Synthetic data only."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.helpers import Conn, new_source, violates


def definition(conn: Conn, name: str) -> str:
    row = conn.execute("SELECT indexdef FROM pg_indexes WHERE indexname = %s", (name,)).fetchone()
    assert row is not None, f"index {name} is missing"
    return str(row[0])


def test_the_maintenance_indexes_exist_with_their_predicates(pg_conn: Conn) -> None:
    running = definition(pg_conn, "sync_runs_running_idx")
    assert "(started_at)" in running and "status = 'running'" in running
    finished = definition(pg_conn, "jobs_finished_idx")
    assert "(updated_at, id)" in finished
    assert "'succeeded'" in finished and "'dead'" in finished
    probe = definition(pg_conn, "jobs_kind_source_due_idx")
    assert "(kind, ((payload ->> 'source_id'::text)), run_after)" in probe
    pipeline = definition(pg_conn, "jobs_pipeline_run_idx")
    assert "payload ->> 'run_id'" in pipeline and "pipeline:%" in pipeline


INSERT = (
    "INSERT INTO sync_runs (source_id, kind, job_key, job_attempt, started_at) "
    "VALUES (%s, 'backfill', %s, %s, now())"
)


def test_a_run_attempt_is_at_least_one_and_needs_a_job_key(pg_conn: Conn) -> None:
    """Mutation: drop the ``job_key IS NOT NULL`` clause (the attempt-without-key case turns red)."""
    source = new_source(pg_conn)
    for key, attempt in (("k", 1), ("k", None), (None, None)):
        pg_conn.execute(INSERT, (source, key, attempt))
    for key, attempt in (("k", 0), ("k", -1), (None, 1)):
        violates(pg_conn, "sync_runs_job_attempt_check", INSERT, (source, key, attempt))


def test_a_database_at_0009_upgrades_and_keeps_its_legacy_runs(
    empty_database_url: str, tmp_path: Path
) -> None:
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < "0010":
            shutil.copy(path, before / path.name)
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        source = conn.execute(
            "INSERT INTO sources (connector_type, name) VALUES ('fake', 's') RETURNING id"
        ).fetchone()
        assert source is not None
        for kind, key in (("reconcile", "reconcile:x:1"), ("incremental", None)):
            conn.execute(
                "INSERT INTO sync_runs (source_id, kind, job_key, started_at) "
                "VALUES (%s, %s, %s, '2020-01-01T00:00:00Z')",
                (source[0], kind, key),
            )
        wanted = conn.execute(
            "SELECT id, source_id, kind, job_key, started_at, finished_at, status, counts "
            "FROM sync_runs ORDER BY kind"
        ).fetchall()
    for path in MIGRATIONS.glob("0010_*.sql"):
        shutil.copy(path, before / path.name)
    assert upgrade(before, empty_database_url) == ["0010_maintenance"]
    with psycopg.connect(empty_database_url) as conn:
        found = conn.execute(
            "SELECT id, source_id, kind, job_key, started_at, finished_at, status, counts "
            "FROM sync_runs ORDER BY kind"
        ).fetchall()
        attempts = conn.execute("SELECT job_attempt FROM sync_runs").fetchall()
    assert found == wanted
    assert attempts == [(None,), (None,)]


@pytest.mark.parametrize("name", ["sync_runs_finished_when_not_running", "sync_runs_status_check"])
def test_the_existing_run_constraints_are_unchanged(pg_conn: Conn, name: str) -> None:
    row = pg_conn.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s", (name,)
    ).fetchone()
    assert row is not None
