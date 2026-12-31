"""M12-12 criterion 1: the migration that adds ``collections.retired_at``, and the tripwire for
later migrations that would touch the retired state (decision 6, "Migrations and scripts").

Real PostgreSQL on throwaway databases; synthetic rows (made-up names) written with direct SQL.
The tripwire is a text scan, not a proof: review reads every migration.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS

OWN_PATTERN = "*_collection_retirement.sql"
_TABLE = re.compile(
    r"(alter table|drop table|truncate( table)?) (if exists )?(only )?"
    r'("?public"?\.)?"?collections"?\b'
)
_COLLECTION_ID = re.compile(r'"?collection_id"?')


def own_migration(directory: Path) -> Path:
    """This item's migration, found by name; exactly one file must match."""
    found = sorted(directory.glob(OWN_PATTERN))
    if len(found) != 1:
        raise AssertionError(f"expected one {OWN_PATTERN}, found {len(found)}")
    return found[0]


def _touches_retirement(sql: str) -> list[str]:
    text = re.sub(r"\s+", " ", sql.lower())
    found = [word for word in ("retired_at", "assets_collection_fk") if word in text]
    if _TABLE.search(text):
        found.append("collections table")
    for statement in text.split(";"):
        statement = statement.strip()
        starts = statement.startswith("update") or statement.startswith("alter table")
        if starts and "assets" in statement and _COLLECTION_ID.search(statement):
            found.append("assets.collection_id")
    return found


def later_migration_problems(directory: Path) -> list[str]:
    """Every migration after this item's own that names the retired state, changes
    ``assets_collection_fk``, alters, drops or truncates ``collections``, or changes
    ``assets.collection_id``."""
    own = own_migration(directory)
    later = [p for p in sorted(directory.glob("*.sql")) if p.name > own.name]
    return [
        f"{path.name}: {problem}"
        for path in later
        for problem in _touches_retirement(path.read_text("utf-8"))
    ]


# M12-106 adds two columns of its own to ``collections`` and nothing else: the tripwire reports that
# file, which its item's security review reads. Every other report fails.
_HISTORY_COLUMNS = (
    "ALTER TABLE collections ADD COLUMN history text, ADD COLUMN history_listed text;"
)


def test_later_migrations_leave_retirement_alone(tmp_path: Path) -> None:
    assert own_migration(MIGRATIONS).name == "0011_collection_retirement.sql"
    (history,) = sorted(MIGRATIONS.glob("*_link_history.sql"))
    assert later_migration_problems(MIGRATIONS) == [f"{history.name}: collections table"]
    statements = [line for line in history.read_text("utf-8").splitlines() if "collections" in line]
    assert [line for line in statements if not line.startswith("--")] == [_HISTORY_COLUMNS]

    def tree(name: str, files: dict[str, str]) -> Path:
        root = tmp_path / name
        root.mkdir()
        for file_name, text in files.items():
            (root / file_name).write_text(text, "utf-8")
        return root

    add = "ALTER TABLE collections ADD COLUMN retired_at timestamptz;"
    own = {"0011_collection_retirement.sql": add}
    base = {"0002_catalog.sql": "CONSTRAINT assets_collection_fk FOREIGN KEY", **own}
    renumbered = {
        "0011_x.sql": "ALTER TABLE assets ADD CONSTRAINT assets_collection_fk CHECK (true);",
        "0012_collection_retirement.sql": add,
    }
    assert later_migration_problems(tree("renumbered", renumbered)) == []
    with pytest.raises(AssertionError):
        later_migration_problems(tree("none", {"0002_catalog.sql": "SELECT 1;"}))
    two = {**base, "0013_collection_retirement.sql": "SELECT 1;"}
    with pytest.raises(AssertionError):
        later_migration_problems(tree("two", two))
    bad = [
        "UPDATE collections SET retired_at = NULL",
        "ALTER TABLE assets DROP CONSTRAINT assets_collection_fk",
        "ALTER TABLE collections ADD COLUMN x integer",
        'ALTER  TABLE  IF EXISTS public."collections" ADD COLUMN x integer',
        "ALTER TABLE ONLY collections ADD COLUMN x integer",
        "DROP TABLE collections",
        "TRUNCATE collections",
        "TRUNCATE TABLE collections",
        "UPDATE assets SET collection_id = NULL",
    ]
    for n, statement in enumerate(bad):
        files = {**base, "0012_x.sql": f"{statement};\n"}
        assert later_migration_problems(tree(f"bad{n}", files)), statement


def _copy(target: Path, *, through_own: bool) -> Path:
    """A copy of every migration before this item's own, and the own one if ``through_own``."""
    own = own_migration(MIGRATIONS)
    target.mkdir()
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name < own.name or (through_own and path.name == own.name):
            shutil.copy(path, target / path.name)
    return target


def _columns(conn: psycopg.Connection[Any]) -> set[tuple[Any, ...]]:
    rows = conn.execute(
        "SELECT table_name, column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema = 'public'"
    ).fetchall()
    return {tuple(row) for row in rows}


def _rows(conn: psycopg.Connection[Any], query: str) -> list[tuple[Any, ...]]:
    return sorted((tuple(row) for row in conn.execute(query.encode()).fetchall()), key=repr)


_SEED = (
    "INSERT INTO sources (id, name, connector_type) VALUES "
    "('00000000-0000-4000-8000-000000000001', 'migrate-src', 'fk');"
    "INSERT INTO collections (id, source_id, external_id, name) VALUES "
    "('00000000-0000-4000-8000-000000000011', '00000000-0000-4000-8000-000000000001', 'c1', 'C 1'),"
    "('00000000-0000-4000-8000-000000000012', '00000000-0000-4000-8000-000000000001', 'c2', 'C 2');"
    "INSERT INTO assets (source_id, collection_id, external_id, path) VALUES "
    "('00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000011', 'x1', 'a'),"
    "('00000000-0000-4000-8000-000000000001', NULL, 'x2', 'b');"
)
_OLD_COLLECTIONS = "SELECT id, source_id, external_id, name FROM collections"


def test_upgrade_from_0010_keeps_collections_live(empty_database_url: str, tmp_path: Path) -> None:
    old = _copy(tmp_path / "old", through_own=False)
    applied = upgrade(old, empty_database_url)
    assert applied[-1] == "0010_maintenance" == sorted(old.glob("*.sql"))[-1].stem
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute(_SEED.encode())
        collections = _rows(conn, _OLD_COLLECTIONS)
        assets = _rows(conn, "SELECT * FROM assets")
    own = own_migration(MIGRATIONS)
    new = _copy(tmp_path / "new", through_own=True)
    assert upgrade(new, empty_database_url) == [own.stem]
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        assert _rows(conn, _OLD_COLLECTIONS) == collections
        assert _rows(conn, "SELECT * FROM assets") == assets
        assert _rows(conn, "SELECT retired_at FROM collections") == [(None,), (None,)]


def test_retired_at_is_the_only_new_column(empty_database_url: str, tmp_path: Path) -> None:
    upgrade(_copy(tmp_path / "old", through_own=False), empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        before = _columns(conn)
    upgrade(_copy(tmp_path / "new", through_own=True), empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        after = _columns(conn)
    assert before <= after
    assert after - before == {
        ("collections", "retired_at", "timestamp with time zone", "YES", None)
    }
