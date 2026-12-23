"""Migration 0024: the purge finds the references of a blob through an index (M12-6)."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.extraction import extraction_purge

Conn = psycopg.Connection[tuple[object, ...]]


def plan(conn: Conn, sql: str, params: Any) -> str:
    conn.execute("SET LOCAL enable_seqscan = off")
    rows = conn.execute(f"EXPLAIN {sql}".encode(), params).fetchall()
    return "\n".join(str(row[0]) for row in rows)


@pytest.mark.parametrize("name", ["_PAGE", "_IS_REFERENCED"])
def test_the_references_of_a_blob_are_found_by_index(pg_conn: Conn, name: str) -> None:
    page = {"before": "2026-01-01", "after": "", "page": 5}
    params: Any = page if name == "_PAGE" else ("a" * 64,)
    found = plan(pg_conn, getattr(content_purge, name), params)
    assert "asset_revisions_content_hash_idx" in found
    assert "extractions_result_hash_idx" in found
    assert "Seq Scan" not in found


def test_the_revisions_of_a_record_are_found_by_index(pg_conn: Conn) -> None:
    found = plan(pg_conn, extraction_purge._PICK, {"before": "2026-01-01", "batch": 5})
    assert "asset_revisions_content_hash_idx" in found
    assert "content_objects_pkey" in found


def test_stored_at_is_described_as_the_last_put(pg_conn: Conn) -> None:
    row = pg_conn.execute(
        "SELECT col_description('content_objects'::regclass, attnum) FROM pg_attribute "
        "WHERE attrelid = 'content_objects'::regclass AND attname = 'stored_at'"
    ).fetchone()
    assert row is not None
    assert "last put" in str(row[0])
