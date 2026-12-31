"""The catalog schema on real PostgreSQL: columns, unique keys, CHECKs, foreign keys, ON DELETE."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.core.migrate import upgrade
from brain.testing.postgres import MIGRATIONS
from tests.core.catalog.helpers import (
    Conn,
    new_asset,
    new_change,
    new_collection,
    new_evidence,
    new_revision,
    new_source,
    scalar,
    sha,
    violates,
)

TABLES = {
    "sources": [
        "id",
        "connector_type",
        "name",
        "config",
        "schedule",
        "reconcile_schedule",
        "enabled",
        "created_at",
        "updated_at",
        "removed_at",  # migration *_source_removal (M13-4)
        "unconfirmed",  # 0029 (M13-16)
    ],
    "collections": [  # 0011; the last two, 0035
        *("id", "source_id", "external_id", "name", "retired_at", "history", "history_listed"),
    ],
    "assets": [
        "id",
        "source_id",
        "collection_id",
        "external_id",
        "path",
        "title",
        "canonical_url",
        "current_revision_id",
        "current_evidence_id",
        "deleted_at",
        "created_at",
    ],
    "asset_revisions": [
        "id",
        "asset_id",
        "source_revision",
        "content_hash",
        "media_type",
        "owner",
        "canonical_url",
        "crawl_status",
        "evidence_id",
        "fetched_at",
        "reason",
        "link_history",  # 0035
    ],
    "asset_changes": [
        "id",
        "asset_id",
        "kind",
        "source_revision",
        "old_path",
        "new_path",
        "change_key",
        "observed_at",
        "seq",
    ],
    "permission_evidence": [
        "id",
        "asset_id",
        "status",
        "principals",
        "read_at",
        "recorded_at",
        "revision_id",  # 0031 (M10-17)
    ],
}


# --- 1. tables ------------------------------------------------------------------------------


@pytest.mark.parametrize("table", sorted(TABLES))
def test_table_has_exactly_the_specified_columns(pg_conn: Conn, table: str) -> None:
    rows = pg_conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    assert [r[0] for r in rows] == TABLES[table]


def test_keys_are_uuid_and_times_are_timestamptz(pg_conn: Conn) -> None:
    rows = pg_conn.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = ANY(%s)",
        (sorted(TABLES),),
    ).fetchall()
    for table, column, data_type in rows:
        if column == "id" or (str(column).endswith("_id") and column != "external_id"):
            assert data_type == "uuid", (table, column)
        if str(column).endswith("_at"):
            assert data_type == "timestamp with time zone", (table, column)


def test_content_hash_is_char_64(pg_conn: Conn) -> None:
    assert (
        scalar(
            pg_conn,
            "SELECT data_type || ':' || character_maximum_length FROM information_schema.columns "
            "WHERE table_name = 'asset_revisions' AND column_name = 'content_hash'",
        )
        == "character:64"
    )


def test_defaults_fill_ids_and_times(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    row = pg_conn.execute(
        "SELECT config, enabled, created_at IS NOT NULL, updated_at IS NOT NULL "
        "FROM sources WHERE id = %s",
        (source,),
    ).fetchone()
    assert row == ({}, True, True, True)


# --- 2. evidence is absent means no access, in the schema's own words ------------------------


def test_schema_comments_state_that_missing_evidence_reads_as_no_access(pg_conn: Conn) -> None:
    column = scalar(
        pg_conn,
        "SELECT col_description('assets'::regclass, ordinal_position::int) "
        "FROM information_schema.columns "
        "WHERE table_name = 'assets' AND column_name = 'current_evidence_id'",
    )
    table = scalar(pg_conn, "SELECT obj_description('permission_evidence'::regclass)")
    for text in (column, table):
        assert "no access" in text
        assert "D5" in text


# --- unique keys -----------------------------------------------------------------------------


def test_source_names_are_unique(pg_conn: Conn) -> None:
    name = f"dup-{uuid4()}"
    new_source(pg_conn, name)
    violates(
        pg_conn,
        "sources_name_key",
        "INSERT INTO sources (connector_type, name) VALUES ('fake', %s)",
        (name,),
    )


def test_collection_external_ids_are_unique_per_source_only(pg_conn: Conn) -> None:
    first, second = new_source(pg_conn), new_source(pg_conn)
    new_collection(pg_conn, first, "c1")
    new_collection(pg_conn, second, "c1")  # the same external id in another source is fine
    violates(
        pg_conn,
        "collections_source_external_key",
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'c1', 'x')",
        (first,),
    )


def test_asset_external_ids_are_unique_per_source_only(pg_conn: Conn) -> None:
    first, second = new_source(pg_conn), new_source(pg_conn)
    new_asset(pg_conn, first, "a1")
    new_asset(pg_conn, second, "a1")
    violates(
        pg_conn,
        "assets_source_external_key",
        "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'a1', 'p')",
        (first,),
    )


def test_source_revisions_are_unique_per_asset_only(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    one, two = new_asset(pg_conn, source, "a1"), new_asset(pg_conn, source, "a2")
    new_revision(pg_conn, one, "r1")
    new_revision(pg_conn, two, "r1")
    violates(
        pg_conn,
        "asset_revisions_asset_revision_key",
        "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
        "VALUES (%s, 'r1', 'failed', 'x')",
        (one,),
    )


def test_change_keys_are_unique_per_asset_only(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    one, two = new_asset(pg_conn, source, "a1"), new_asset(pg_conn, source, "a2")
    new_change(pg_conn, one, "k1")
    new_change(pg_conn, two, "k1")
    violates(
        pg_conn,
        "asset_changes_asset_change_key",
        "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, 'changed', 'k1')",
        (one,),
    )


# --- CHECK constraints -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("constraint", "query"),
    [
        (
            "sources_connector_type_not_blank",
            "INSERT INTO sources (connector_type, name) VALUES (' ', 'n1')",
        ),
        (
            "sources_name_not_blank",
            "INSERT INTO sources (connector_type, name) VALUES ('fake', '  ')",
        ),
        (
            "sources_config_is_object",
            "INSERT INTO sources (connector_type, name, config) VALUES ('fake', 'n2', '[]')",
        ),
        (
            "sources_schedule_not_blank",
            "INSERT INTO sources (connector_type, name, schedule) VALUES ('fake', 'n3', '')",
        ),
        (
            "sources_reconcile_schedule_not_blank",
            "INSERT INTO sources (connector_type, name, reconcile_schedule) "
            "VALUES ('fake', 'n4', ' ')",
        ),
    ],
)
def test_source_checks(pg_conn: Conn, constraint: str, query: str) -> None:
    violates(pg_conn, constraint, query)


def test_asset_checks(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    violates(
        pg_conn,
        "assets_external_id_not_blank",
        "INSERT INTO assets (source_id, external_id, path) VALUES (%s, ' ', 'p')",
        (source,),
    )
    violates(
        pg_conn,
        "assets_path_not_blank",
        "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'a', '')",
        (source,),
    )


@pytest.mark.parametrize(
    ("constraint", "status", "hash_value"),
    [
        ("asset_revisions_crawl_status_check", "bogus", None),
        ("asset_revisions_hash_iff_fetched", "fetched", None),
        ("asset_revisions_hash_iff_fetched", "failed", sha("x")),
        ("asset_revisions_hash_iff_fetched", "denied", sha("x")),
        ("asset_revisions_hash_iff_fetched", "skipped", sha("x")),
        ("asset_revisions_content_hash_hex", "fetched", sha("x").upper()),
        ("asset_revisions_content_hash_hex", "fetched", "g" * 64),
        ("asset_revisions_content_hash_hex", "fetched", "a" * 63),
    ],
)
def test_revision_checks(
    pg_conn: Conn, constraint: str, status: str, hash_value: str | None
) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    violates(
        pg_conn,
        constraint,
        "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
        "VALUES (%s, 'r', %s, %s)",
        (asset, hash_value, status),
    )


def test_a_hash_longer_than_64_characters_is_rejected(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    with pytest.raises(psycopg.errors.StringDataRightTruncation), pg_conn.transaction():
        pg_conn.execute(
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "VALUES (%s, 'r', %s, 'fetched')",
            (asset, "a" * 65),
        )


@pytest.mark.parametrize("status", ["failed", "denied", "skipped"])
def test_a_revision_that_was_not_fetched_has_no_hash(pg_conn: Conn, status: str) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    pg_conn.execute(
        "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
        "VALUES (%s, 'r', %s, 'x')",
        (asset, status),
    )


def test_a_blank_source_revision_is_rejected(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    violates(
        pg_conn,
        "asset_revisions_source_revision_not_blank",
        "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
        "VALUES (%s, ' ', 'failed', 'x')",
        (asset,),
    )


def test_change_checks(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    insert = "INSERT INTO asset_changes (asset_id, kind, change_key, old_path, new_path) "
    violates(
        pg_conn,
        "asset_changes_kind_check",
        insert + "VALUES (%s, 'moved', 'k', NULL, NULL)",
        (asset,),
    )
    violates(
        pg_conn,
        "asset_changes_change_key_not_blank",
        insert + "VALUES (%s, 'added', ' ', NULL, NULL)",
        (asset,),
    )
    for old, new in [(None, "b"), ("a", None), (None, None), ("a", "a")]:
        violates(
            pg_conn,
            "asset_changes_rename_has_both_paths",
            insert + "VALUES (%s, 'renamed', 'k', %s, %s)",
            (asset, old, new),
        )
    pg_conn.execute(insert + "VALUES (%s, 'ignored', 'ok-ignored', NULL, NULL)", (asset,))
    pg_conn.execute(insert + "VALUES (%s, 'renamed', 'ok', 'a', 'b')", (asset,))


def test_evidence_checks(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    insert = "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
    violates(
        pg_conn,
        "permission_evidence_status_check",
        insert + "VALUES (%s, 'maybe', '{}', now())",
        (asset,),
    )
    for status in ("unknown", "error"):
        violates(
            pg_conn,
            "permission_evidence_principals_only_when_known",
            insert + "VALUES (%s, %s, ARRAY['public'], now())",
            (asset, status),
        )
        pg_conn.execute(insert + "VALUES (%s, %s, '{}', now())", (asset, status))
    pg_conn.execute(insert + "VALUES (%s, 'known', '{}', now())", (asset,))  # known, nobody
    pg_conn.execute(
        insert + "VALUES (%s, 'known', ARRAY['public', 'fs:gid/1000'], now())", (asset,)
    )
    violates(
        pg_conn,
        "permission_evidence_principals_clean",
        insert + "VALUES (%s, 'known', ARRAY['public', NULL], now())",
        (asset,),
    )
    violates(
        pg_conn,
        "permission_evidence_principals_clean",
        insert + "VALUES (%s, 'known', ARRAY['public', ''], now())",
        (asset,),
    )


def test_evidence_requires_read_at_and_principals(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    with pytest.raises(psycopg.errors.NotNullViolation), pg_conn.transaction():
        pg_conn.execute(
            "INSERT INTO permission_evidence (asset_id, status) VALUES (%s, 'unknown')", (asset,)
        )
    with pytest.raises(psycopg.errors.NotNullViolation), pg_conn.transaction():
        pg_conn.execute(
            "INSERT INTO permission_evidence (asset_id, status, principals, read_at) "
            "VALUES (%s, 'known', NULL, now())",
            (asset,),
        )


# --- 7. foreign keys: no orphans -------------------------------------------------------------


def test_no_orphan_rows(pg_conn: Conn) -> None:
    ghost = uuid4()
    source = new_source(pg_conn)
    violates(
        pg_conn,
        "collections_source_fk",
        "INSERT INTO collections (source_id, external_id, name) VALUES (%s, 'c', 'c')",
        (ghost,),
    )
    violates(
        pg_conn,
        "assets_source_fk",
        "INSERT INTO assets (source_id, external_id, path) VALUES (%s, 'a', 'p')",
        (ghost,),
    )
    violates(
        pg_conn,
        "asset_revisions_asset_fk",
        "INSERT INTO asset_revisions (asset_id, source_revision, crawl_status, reason) "
        "VALUES (%s, 'r', 'failed', 'x')",
        (ghost,),
    )
    violates(
        pg_conn,
        "asset_changes_asset_fk",
        "INSERT INTO asset_changes (asset_id, kind, change_key) VALUES (%s, 'added', 'k')",
        (ghost,),
    )
    violates(
        pg_conn,
        "permission_evidence_asset_fk",
        "INSERT INTO permission_evidence (asset_id, status, read_at) VALUES (%s, 'unknown', now())",
        (ghost,),
    )
    violates(
        pg_conn,
        "assets_collection_fk",
        "INSERT INTO assets (source_id, collection_id, external_id, path) "
        "VALUES (%s, %s, 'a', 'p')",
        (source, ghost),
    )


def test_an_asset_cannot_sit_in_another_sources_collection(pg_conn: Conn) -> None:
    mine, other = new_source(pg_conn), new_source(pg_conn)
    foreign = new_collection(pg_conn, other)
    violates(
        pg_conn,
        "assets_collection_fk",
        "INSERT INTO assets (source_id, collection_id, external_id, path) "
        "VALUES (%s, %s, 'a', 'p')",
        (mine, foreign),
    )


def test_pointers_cannot_name_another_assets_rows(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    mine, other = new_asset(pg_conn, source, "a1"), new_asset(pg_conn, source, "a2")
    foreign_revision = new_revision(pg_conn, other)
    foreign_evidence = new_evidence(pg_conn, other)
    violates(
        pg_conn,
        "assets_current_revision_fk",
        "UPDATE assets SET current_revision_id = %s WHERE id = %s",
        (foreign_revision, mine),
    )
    violates(
        pg_conn,
        "assets_current_evidence_fk",
        "UPDATE assets SET current_evidence_id = %s WHERE id = %s",
        (foreign_evidence, mine),
    )
    violates(
        pg_conn,
        "asset_revisions_evidence_fk",
        "INSERT INTO asset_revisions "
        "(asset_id, source_revision, crawl_status, evidence_id, reason) "
        "VALUES (%s, 'r', 'failed', %s, 'x')",
        (mine, foreign_evidence),
    )
    violates(
        pg_conn,
        "assets_current_revision_fk",
        "UPDATE assets SET current_revision_id = %s WHERE id = %s",
        (uuid4(), mine),
    )


def test_own_pointers_are_accepted(pg_conn: Conn) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    revision, evidence = new_revision(pg_conn, asset), new_evidence(pg_conn, asset)
    pg_conn.execute(
        "UPDATE assets SET current_revision_id = %s, current_evidence_id = %s WHERE id = %s",
        (revision, evidence, asset),
    )


def _count(conn: Conn, table: str, asset: UUID) -> int:
    return int(scalar(conn, f"SELECT count(*) FROM {table} WHERE asset_id = %s", (asset,)))


def test_deleting_an_asset_removes_its_own_history_and_nothing_else(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    collection = new_collection(pg_conn, source)
    asset = new_asset(pg_conn, source, "a1", collection)
    other = new_asset(pg_conn, source, "a2")
    new_change(pg_conn, asset)
    new_change(pg_conn, other)
    revision, evidence = new_revision(pg_conn, asset), new_evidence(pg_conn, asset)
    # the circular references (current pointers) must not block the cascade
    pg_conn.execute(
        "UPDATE assets SET current_revision_id = %s, current_evidence_id = %s WHERE id = %s",
        (revision, evidence, asset),
    )
    pg_conn.execute("DELETE FROM assets WHERE id = %s", (asset,))
    for table in ("asset_revisions", "asset_changes", "permission_evidence"):
        assert _count(pg_conn, table, asset) == 0
    assert _count(pg_conn, "asset_changes", other) == 1
    assert scalar(pg_conn, "SELECT count(*) FROM collections WHERE id = %s", (collection,)) == 1


def test_a_source_or_collection_with_assets_cannot_be_deleted(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    collection = new_collection(pg_conn, source)
    new_asset(pg_conn, source, "a1", collection)
    for query, params in [
        ("DELETE FROM sources WHERE id = %s", (source,)),
        ("DELETE FROM collections WHERE id = %s", (collection,)),
    ]:
        with pytest.raises(psycopg.errors.ForeignKeyViolation), pg_conn.transaction():
            pg_conn.execute(query, params)


def test_a_current_revision_or_evidence_cannot_be_deleted_from_under_its_asset(
    pg_conn: Conn,
) -> None:
    asset = new_asset(pg_conn, new_source(pg_conn))
    revision, evidence = new_revision(pg_conn, asset), new_evidence(pg_conn, asset)
    pg_conn.execute(
        "UPDATE assets SET current_revision_id = %s, current_evidence_id = %s WHERE id = %s",
        (revision, evidence, asset),
    )
    for query, params in [
        ("DELETE FROM asset_revisions WHERE id = %s", (revision,)),
        ("DELETE FROM permission_evidence WHERE id = %s", (evidence,)),
    ]:
        with pytest.raises(psycopg.errors.ForeignKeyViolation), pg_conn.transaction():
            pg_conn.execute(query, params)


def test_evidence_names_a_revision_of_its_own_asset_checked_at_commit(pg_conn: Conn) -> None:
    """M10-17: a revision that evidence names can be deleted only with that evidence, in any order
    within one transaction, and never leaves an update behind, which the append-only trigger
    refuses."""
    source = new_source(pg_conn)
    asset, other = new_asset(pg_conn, source, "a1"), new_asset(pg_conn, source, "a2")
    revision, foreign = new_revision(pg_conn, asset), new_revision(pg_conn, other)
    insert = (
        "INSERT INTO permission_evidence (asset_id, status, read_at, revision_id) "
        "VALUES (%s, 'known', now(), %s)"
    )
    delete = "DELETE FROM asset_revisions WHERE id = %s"
    commit = "SET CONSTRAINTS permission_evidence_revision_fk IMMEDIATE"  # as a commit asks it

    def refused(query: str, *params: UUID) -> None:
        with pg_conn.transaction(force_rollback=True):
            pg_conn.execute(query.encode(), params)
            violates(pg_conn, "permission_evidence_revision_fk", commit)

    refused(insert, asset, foreign)
    refused(insert, asset, uuid4())
    pg_conn.execute(insert, (asset, revision))
    pg_conn.execute(insert, (asset, None))
    refused(delete, revision)
    with pg_conn.transaction():
        pg_conn.execute(delete, (revision,))
        pg_conn.execute("DELETE FROM permission_evidence WHERE asset_id = %s", (asset,))
        pg_conn.execute(commit)
    assert _count(pg_conn, "permission_evidence", asset) == 0


def test_an_unreferenced_source_and_collection_can_be_deleted(pg_conn: Conn) -> None:
    source = new_source(pg_conn)
    collection = new_collection(pg_conn, source)
    pg_conn.execute("DELETE FROM collections WHERE id = %s", (collection,))
    pg_conn.execute("DELETE FROM sources WHERE id = %s", (source,))


# --- 8. the migration ------------------------------------------------------------------------


def _tables(url: str) -> set[str]:
    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    return {str(r[0]) for r in rows}


def test_migration_applies_on_an_empty_database(empty_database_url: str) -> None:
    applied = upgrade(MIGRATIONS, empty_database_url)
    assert applied[:2] == ["0001_base", "0002_catalog"]
    assert _tables(empty_database_url) >= set(TABLES)


def test_migration_applies_after_the_base(empty_database_url: str, tmp_path: Path) -> None:
    base_only = tmp_path / "base"
    base_only.mkdir()
    shutil.copy(MIGRATIONS / "0001_base.sql", base_only)
    assert upgrade(base_only, empty_database_url) == ["0001_base"]
    assert not _tables(empty_database_url) & set(TABLES)
    assert upgrade(MIGRATIONS, empty_database_url)[0] == "0002_catalog"
    assert _tables(empty_database_url) >= set(TABLES)
    assert upgrade(MIGRATIONS, empty_database_url) == []


def test_cli_upgrade_creates_the_catalog(empty_database_url: str, tmp_path: Path) -> None:
    parts = conninfo_to_dict(empty_database_url)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "database_password").write_text(str(parts["password"]))
    env = {
        "PATH": "/usr/bin:/bin",
        "BRAIN_DATABASE_HOST": str(parts["host"]),
        "BRAIN_DATABASE_PORT": str(parts["port"]),
        "BRAIN_DATABASE_NAME": str(parts["dbname"]),
        "BRAIN_DATABASE_USER": str(parts["user"]),
        "BRAIN_SECRETS_DIR": str(secrets),
        "BRAIN_MIGRATIONS_DIR": str(MIGRATIONS),
    }
    result = subprocess.run(
        [sys.executable, "-m", "brain.core.migrate", "upgrade"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "applied 0002_catalog" in result.stdout.splitlines()
    assert _tables(empty_database_url) >= set(TABLES)
