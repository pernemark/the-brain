"""Migration 0030 on a database with manifests of the release before it (M08-31). Real PostgreSQL,
synthetic data."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS

NEW = "0030_code_index_unserved"
# As the release before this one writes it, which can still run after the migration.
WRITE = (
    "INSERT INTO code_index_snapshots (source_id, repo_key, snapshot, created_at, files) "
    "SELECT id, 'r1', repeat(%s, 64), now(), 1 FROM sources ON CONFLICT "
    "(source_id, repo_key, snapshot) DO UPDATE SET created_at = excluded.created_at"
)


def test_on_a_filled_database(empty_database_url: str, tmp_path: Path) -> None:
    before = tmp_path / "migrations"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("[0-9]*.sql")):
        if path.stem < NEW:
            shutil.copy(path, before)
    upgrade(before, empty_database_url)
    held = "SELECT snapshot, unserved, waited FROM code_index_snapshots ORDER BY 1"
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute("INSERT INTO sources (name, connector_type) VALUES ('old', 'github')")
        conn.execute(WRITE, ("a",))

        assert upgrade(MIGRATIONS, empty_database_url)[0] == NEW

        assert conn.execute(held).fetchall() == [("a" * 64, 0, False)]
        conn.execute("UPDATE code_index_snapshots SET unserved = 2, waited = true")
        conn.execute(WRITE, ("a",))  # the same files again: what the jobs saw stays
        conn.execute(WRITE, ("b",))
        assert conn.execute(held).fetchall() == [("a" * 64, 2, True), ("b" * 64, 0, False)]
        for change, error in (
            ("unserved = -1", psycopg.errors.CheckViolation),
            ("unserved = NULL", psycopg.errors.NotNullViolation),
            ("waited = NULL", psycopg.errors.NotNullViolation),
        ):
            with pytest.raises(error):
                conn.execute(f"UPDATE code_index_snapshots SET {change}".encode())
