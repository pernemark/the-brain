"""Migration 0012: each constraint refuses what breaks it (M07-2 criterion 1)."""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.extraction.document_policy import FAILURE_REASONS
from brain.testing.postgres import MIGRATIONS

Conn = psycopg.Connection[tuple[object, ...]]
BLOB = "a" * 64
RESULT = "b" * 64

RECORD = (
    "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
    "reason, result_hash) VALUES (%s, 'text/plain', %s, '1', %s, %s, %s) RETURNING id"
)
LINK = (
    "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, extraction_id) "
    "VALUES (%s, %s, '', %s, %s)"
)


def one(conn: Conn, sql: str, *params: object) -> Any:
    row = conn.execute(sql.encode(), params).fetchone()
    assert row is not None
    return row[0]


def refused(conn: Conn, constraint: str, sql: str, *params: object) -> None:
    with pytest.raises(psycopg.errors.IntegrityError) as caught, conn.transaction():
        conn.execute(sql.encode(), params)
    assert caught.value.diag.constraint_name == constraint


@pytest.fixture
def revisions(pg_conn: Conn) -> list[tuple[UUID, UUID]]:
    """Two assets with one fetched revision each: (asset id, revision id)."""
    source = one(
        pg_conn,
        "INSERT INTO sources (name, connector_type) VALUES ('m07-2', 'fake') RETURNING id",
    )
    made = []
    for name in ("a", "b"):
        asset = one(
            pg_conn,
            "INSERT INTO assets (source_id, external_id, path) VALUES (%s, %s, %s) RETURNING id",
            source,
            name,
            name,
        )
        revision = one(
            pg_conn,
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "VALUES (%s, '1', %s, 'fetched') RETURNING id",
            asset,
            BLOB,
        )
        made.append((asset, revision))
    return made


def test_it_is_the_next_migration() -> None:
    names = sorted(path.name for path in MIGRATIONS.glob("*.sql"))
    assert "0012_extraction_records.sql" in names


@pytest.mark.parametrize(
    ("constraint", "status", "reason", "result"),
    [
        ("extractions_reason_iff_failed", "failed", None, None),
        ("extractions_reason_iff_failed", "extracted", "corrupt", RESULT),
        ("extractions_result_iff_extracted", "extracted", None, None),
        ("extractions_result_iff_extracted", "failed", "corrupt", RESULT),
        ("extractions_reason_check", "failed", "some exception text", None),
        ("extractions_status_check", "pending", None, None),
        ("extractions_result_hash_hex", "extracted", None, "xyz"),
    ],
)
def test_each_record_check(
    pg_conn: Conn, constraint: str, status: str, reason: str | None, result: str | None
) -> None:
    refused(pg_conn, constraint, RECORD, BLOB, "fake", status, reason, result)


def test_the_source_hash_is_hex(pg_conn: Conn) -> None:
    refused(pg_conn, "extractions_content_hash_hex", RECORD, "XYZ", "f", "failed", "corrupt", None)


def test_the_key_is_unique(pg_conn: Conn) -> None:
    one(pg_conn, RECORD, BLOB, "fake", "failed", "corrupt", None)
    refused(pg_conn, "extractions_key", RECORD, BLOB, "fake", "failed", "encrypted", None)


def test_the_reason_list_is_the_failure_reasons(pg_conn: Conn) -> None:
    definition = one(
        pg_conn,
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conname = 'extractions_reason_check'",
    )
    listed = re.findall(r"'([^']*)'", definition)
    assert sorted(listed) == sorted(FAILURE_REASONS)
    for reason in FAILURE_REASONS:
        one(pg_conn, RECORD, BLOB, f"x-{reason}", "failed", reason, None)


@pytest.mark.parametrize(
    ("constraint", "outcome", "linked"),
    [
        ("revision_extractions_record_iff_extractor", "no_extractor", True),
        ("revision_extractions_record_iff_extractor", "failed", False),
        ("revision_extractions_record_iff_extractor", "extracted", False),
        ("revision_extractions_outcome_check", "pending", True),
    ],
)
def test_each_link_check(
    pg_conn: Conn,
    revisions: list[tuple[UUID, UUID]],
    constraint: str,
    outcome: str,
    linked: bool,
) -> None:
    record = one(pg_conn, RECORD, BLOB, "fake", "failed", "corrupt", None)
    asset, revision = revisions[0]
    refused(pg_conn, constraint, LINK, revision, asset, outcome, record if linked else None)


def test_a_link_cannot_name_another_assets_revision(
    pg_conn: Conn, revisions: list[tuple[UUID, UUID]]
) -> None:
    (asset, _), (_, other) = revisions
    refused(
        pg_conn,
        "revision_extractions_asset_revision_fk",
        LINK,
        other,
        asset,
        "no_extractor",
        None,
    )


def test_deleting_a_revision_deletes_its_link(
    pg_conn: Conn, revisions: list[tuple[UUID, UUID]]
) -> None:
    for asset, revision in revisions:
        pg_conn.execute(LINK.encode(), (revision, asset, "no_extractor", None))
    pg_conn.execute("DELETE FROM asset_revisions WHERE id = %s", (revisions[0][1],))
    left = pg_conn.execute("SELECT revision_id FROM revision_extractions").fetchall()
    assert left == [(revisions[1][1],)]
