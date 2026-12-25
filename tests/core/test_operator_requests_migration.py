"""Migration 0029 on a filled database (M13-16 criterion 7). Real PostgreSQL, synthetic data."""

from __future__ import annotations

import shutil
from pathlib import Path

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS

NEW = "0029_operator_requests"
SOURCES = 2_000


def test_on_a_filled_database(empty_database_url: str, tmp_path: Path) -> None:
    before = tmp_path / "migrations"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("[0-9]*.sql")):
        if path.stem < NEW:
            shutil.copy(path, before)
    upgrade(before, empty_database_url)
    # `ctid`: where each row lies. Its size of 32 KB makes a table that is written anew cost time.
    held = "SELECT ctid::text, to_jsonb(s) - 'unconfirmed' FROM sources s ORDER BY name"
    file = "SELECT pg_relation_filenode('sources')"
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO sources (name, connector_type, config, enabled, removed_at) "
            "SELECT 'source-' || n, 'web', jsonb_build_object('a', repeat(md5(n::text), 1000)), "
            "n %% 3 = 0, CASE WHEN n %% 3 = 1 THEN now() END FROM generate_series(1, %s) n",
            (SOURCES,),
        )
        rows, node = conn.execute(held).fetchall(), conn.execute(file).fetchone()
        assert len(rows) == SOURCES

        assert upgrade(MIGRATIONS, empty_database_url)[0] == NEW

        assert conn.execute(held).fetchall() == rows
        assert conn.execute(file).fetchone() == node  # the table was not written anew
        marks = conn.execute("SELECT unconfirmed, count(*) FROM sources GROUP BY 1").fetchall()
        assert marks == [(False, SOURCES)]
        # What the release before this one writes still works, and has the mark false.
        conn.execute("UPDATE sources SET enabled = false, updated_at = now()")
        conn.execute("INSERT INTO sources (name, connector_type) VALUES ('new', 'web')")
        assert conn.execute("SELECT DISTINCT unconfirmed FROM sources").fetchall() == [(False,)]
        with pytest.raises(psycopg.errors.IntegrityConstraintViolation):
            conn.execute("UPDATE sources SET unconfirmed = true WHERE name = 'source-3'")
        assert conn.execute("SELECT count(*) FROM operator_requests").fetchone() == (0,)
