"""Migration 0008 (M12-7 criterion 1) on real PostgreSQL: ``source_secret_bindings``, each CHECK
on its own, the cascade with its source, and the migration on a database at the previous head.
Synthetic names only."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.helpers import Conn, new_source, scalar, violates

DIGEST = "ab" * 32
INSERT = (
    "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
    "VALUES (%s, %s, %s)"
)


def test_the_table_has_the_specified_columns(pg_conn: Conn) -> None:
    rows = pg_conn.execute(
        "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
        "WHERE table_name = 'source_secret_bindings' ORDER BY ordinal_position"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("source_id", "uuid", "NO"),
        ("config_digest", "text", "NO"),
        ("secret_names", "ARRAY", "NO"),
        ("bound_at", "timestamp with time zone", "NO"),
    ]
    comment = scalar(pg_conn, "SELECT obj_description('source_secret_bindings'::regclass)")
    assert "never values" in comment
    assert "only by the operator path" in comment


def test_a_valid_row_is_accepted(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    names = ["a_token", "b.key", "C-1", "x" * 128, *[f"n{i}" for i in range(60)]]
    pg_conn.execute(INSERT, (source, DIGEST, names))
    assert (
        scalar(
            pg_conn,
            "SELECT cardinality(secret_names) FROM source_secret_bindings WHERE source_id = %s",
            (source,),
        )
        == 64
    )


@pytest.mark.parametrize(
    ("constraint", "names", "digest"),
    [
        ("source_secret_bindings_count_check", [], DIGEST),
        ("source_secret_bindings_count_check", [f"n{i}" for i in range(65)], DIGEST),
        ("source_secret_bindings_count_check", [["a_token"], ["b_token"]], DIGEST),
        ("source_secret_bindings_no_null_check", ["a_token", None], DIGEST),
        ("source_secret_bindings_names_check", ["a/b"], DIGEST),
        ("source_secret_bindings_names_check", ["..x"], DIGEST),
        ("source_secret_bindings_names_check", ["a..b"], DIGEST),
        ("source_secret_bindings_names_check", ["a b"], DIGEST),
        ("source_secret_bindings_names_check", [".hidden"], DIGEST),
        ("source_secret_bindings_names_check", [""], DIGEST),
        ("source_secret_bindings_names_check", ["x" * 129], DIGEST),
        ("source_secret_bindings_names_check", ["t\u043eken"], DIGEST),
        ("source_secret_bindings_names_check", ["a_token\n"], DIGEST),
        ("source_secret_bindings_distinct_check", ["a_token", "a_token"], DIGEST),
        ("source_secret_bindings_digest_check", ["a_token"], "a" * 63),
        ("source_secret_bindings_digest_check", ["a_token"], "A" * 64),
        ("source_secret_bindings_digest_check", ["a_token"], "a" * 64 + "\n"),
    ],
    ids=[
        "empty",
        "65-names",
        "two-dimensions",
        "null-element",
        "slash",
        "dotdot-prefix",
        "dotdot-inside",
        "space",
        "hidden",
        "blank",
        "129-chars",
        "non-ascii",
        "newline",
        "duplicate",
        "63-char-digest",
        "upper-case-digest",
        "digest-newline",
    ],
)
def test_each_check_refuses_on_its_own(
    pg_conn: Conn, constraint: str, names: list[Any], digest: str
) -> None:
    """Mutation 14: dropping any one CHECK lets its row in (or fails on another constraint)."""
    source = new_source(pg_conn)
    violates(pg_conn, constraint, INSERT, (source, digest, names))


def test_a_null_column_is_refused(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    with pytest.raises(psycopg.errors.NotNullViolation), pg_conn.transaction():
        pg_conn.execute(INSERT, (source, DIGEST, None))
    with pytest.raises(psycopg.errors.NotNullViolation), pg_conn.transaction():
        pg_conn.execute(INSERT, (source, None, ["a_token"]))


def test_a_binding_needs_an_existing_source_and_one_row_per_source(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    pg_conn.execute(INSERT, (source, DIGEST, ["a_token"]))
    violates(pg_conn, "source_secret_bindings_pkey", INSERT, (source, DIGEST, ["b_token"]))
    violates(
        pg_conn,
        "source_secret_bindings_source_id_fkey",
        INSERT,
        ("00000000-0000-0000-0000-000000000001", DIGEST, ["a_token"]),
    )


def test_deleting_a_source_removes_its_binding(pg_conn: Conn) -> None:
    """Mutation 14: without ``ON DELETE CASCADE`` the delete fails on the foreign key."""
    source = new_source(pg_conn)
    other = new_source(pg_conn)
    pg_conn.execute(INSERT, (source, DIGEST, ["a_token"]))
    pg_conn.execute(INSERT, (other, DIGEST, ["a_token"]))
    pg_conn.execute("DELETE FROM sources WHERE id = %s", (source,))
    count = "SELECT count(*) FROM source_secret_bindings WHERE source_id = %s"
    assert scalar(pg_conn, count, (source,)) == 0
    assert scalar(pg_conn, count, (other,)) == 1


def test_the_migration_applies_at_the_previous_head_and_binds_nothing(
    empty_database_url: str, tmp_path: Path
) -> None:
    """Applies 0001 to 0007 with a source, then 0008: the source exists and is unbound; a second
    ``upgrade`` applies nothing (decision 8: no backfill)."""
    before = tmp_path / "before"
    before.mkdir()
    for path in sorted(MIGRATIONS.glob("000[1-7]_*.sql")):
        shutil.copy(path, before / path.name)
    upgrade(before, empty_database_url)
    with psycopg.connect(empty_database_url, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO sources (connector_type, name, config) "
            "VALUES ('fake', 's', '{\"credential_ref\": \"a_token\"}')"
        )
    for path in sorted(MIGRATIONS.glob("0008_*.sql")):
        shutil.copy(path, before / path.name)
    assert upgrade(before, empty_database_url) == ["0008_secret_bindings"]
    assert upgrade(before, empty_database_url) == []
    with psycopg.connect(empty_database_url) as conn:
        assert scalar(conn, "SELECT count(*) FROM sources") == 1
        assert scalar(conn, "SELECT count(*) FROM source_secret_bindings") == 0
