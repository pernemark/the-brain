"""Migration 0024: the purge finds the references of a blob, and the links of a record, through an
index (M12-29 criterion 7)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.extraction import extraction_purge

Conn = psycopg.Connection[tuple[object, ...]]
ROWS = 20_000

INDEXES = {
    "asset_revisions_content_hash_idx": ("asset_revisions", "content_hash"),
    "extractions_result_hash_idx": ("extractions", "result_hash"),
    "revision_extractions_extraction_idx": ("revision_extractions", "extraction_id"),
}

# One item with ROWS revisions, each with a blob, a record with a result, and the link to it.
_HASH = "encode(sha256(convert_to({0} || n, 'UTF8')), 'hex')"
_FILL = (
    "INSERT INTO sources (name, connector_type) VALUES ('m12-29', 'fake')",
    "INSERT INTO assets (source_id, external_id, path) SELECT id, 'x', 'x' FROM sources "
    "WHERE name = 'm12-29'",
    "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
    f"SELECT a.id, n::text, {_HASH.format("'s'")}, 'fetched' "
    f"FROM assets a, generate_series(1, {ROWS}) n WHERE a.external_id = 'x'",
    "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
    f"result_hash) SELECT {_HASH.format("'s'")}, 'text/plain', 'm12-29', '1', 'extracted', "
    f"{_HASH.format("'r'")} FROM generate_series(1, {ROWS}) n",
    "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, extraction_id) "
    "SELECT r.id, r.asset_id, 's', 'extracted', e.id FROM extractions e "
    "JOIN asset_revisions r ON r.content_hash = e.content_hash::char(64) "
    "WHERE e.extractor = 'm12-29'",
    f"INSERT INTO content_objects (content_hash, size, media_type) SELECT {_HASH.format('k')}, 1, "
    f"'text/plain' FROM generate_series(1, {ROWS}) n, (VALUES ('s'), ('r')) AS kinds (k)",
    "INSERT INTO extraction_parts (extraction_id, kind, position, format, part_hash) "
    "SELECT id, 'text', 0, 1, result_hash FROM extractions WHERE extractor = 'm12-29'",
    "ANALYZE asset_revisions, extractions, revision_extractions, content_objects, extraction_parts",
)


@pytest.fixture
def filled(pg_conn: Conn) -> Conn:
    for statement in _FILL:
        pg_conn.execute(statement.encode())
    return pg_conn


def plan(conn: Conn, sql: str, params: Any) -> str:
    rows = conn.execute(f"EXPLAIN {sql}".encode(), params).fetchall()
    return "\n".join(str(row[0]) for row in rows)


@pytest.mark.parametrize("name", sorted(INDEXES))
def test_each_index_has_its_column_and_condition(pg_conn: Conn, name: str) -> None:
    table, column = INDEXES[name]
    row = pg_conn.execute("SELECT indexdef FROM pg_indexes WHERE indexname = %s", (name,))
    found = row.fetchone()
    assert found is not None
    assert str(found[0]) == (
        f"CREATE INDEX {name} ON public.{table} USING btree ({column}) WHERE ({column} IS NOT NULL)"
    )


def test_the_references_of_a_blob_are_found_by_index(filled: Conn) -> None:
    found = plan(filled, content_purge._IS_REFERENCED, ("a" * 64,))
    assert "asset_revisions_content_hash_idx" in found
    assert "extractions_result_hash_idx" in found
    assert "extraction_parts_part_hash_idx" in found
    assert "Seq Scan" not in found


def test_the_links_of_a_record_are_found_by_index(filled: Conn) -> None:
    """What the foreign key reads when a record is deleted."""
    record = filled.execute("SELECT id FROM extractions LIMIT 1").fetchone()
    assert record is not None
    found = plan(
        filled, "SELECT 1 FROM revision_extractions WHERE extraction_id = %s FOR KEY SHARE", record
    )
    assert "revision_extractions_extraction_idx" in found


def test_a_locked_record_is_checked_by_index(filled: Conn) -> None:
    record = filled.execute("SELECT id FROM extractions LIMIT 1").fetchone()
    assert record is not None
    found = plan(
        filled, extraction_purge._DELETE, {"ids": [record[0]], "before": "2026-01-01T00:00:00Z"}
    )
    assert "asset_revisions_content_hash_idx" in found
    assert "Seq Scan" not in found


def test_stored_at_is_described_as_the_last_put(pg_conn: Conn) -> None:
    row = pg_conn.execute(
        "SELECT col_description('content_objects'::regclass, attnum) FROM pg_attribute "
        "WHERE attrelid = 'content_objects'::regclass AND attname = 'stored_at'"
    ).fetchone()
    assert row is not None
    assert "last put" in str(row[0])
