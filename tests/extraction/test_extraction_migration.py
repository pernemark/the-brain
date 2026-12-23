"""Migrations 0012, 0015 and 0022: each constraint refuses what breaks it (M07-2 criterion 1, M07-3
criterion 1, M07-10 criterion 1)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core.migrate import upgrade
from brain.extraction.document_policy import FAILURE_REASONS
from brain.testing import services
from brain.testing.postgres import MIGRATIONS, temporary_database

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


LIMITED = (
    "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
    "reason, result_hash, max_item_bytes, timeout_ms) "
    "VALUES (%s, 'text/plain', %s, '1', %s, %s, %s, %s, %s) RETURNING id"
)


def one(conn: Conn, sql: str, *params: object) -> Any:
    row = conn.execute(sql.encode(), params).fetchone()
    assert row is not None
    return row[0]


def refused(conn: Conn, constraint: str, sql: str, *params: object) -> None:
    with pytest.raises(psycopg.errors.IntegrityError) as caught, conn.transaction():
        conn.execute(sql.encode(), params)
    assert caught.value.diag.constraint_name == constraint


def _two_revisions(conn: Conn) -> list[tuple[UUID, UUID]]:
    """Two assets with one fetched revision each: (asset id, revision id)."""
    source = one(
        conn,
        "INSERT INTO sources (name, connector_type) VALUES ('m07-2', 'fake') RETURNING id",
    )
    made = []
    for name in ("a", "b"):
        asset = one(
            conn,
            "INSERT INTO assets (source_id, external_id, path) VALUES (%s, %s, %s) RETURNING id",
            source,
            name,
            name,
        )
        revision = one(
            conn,
            "INSERT INTO asset_revisions (asset_id, source_revision, content_hash, crawl_status) "
            "VALUES (%s, '1', %s, 'fetched') RETURNING id",
            asset,
            BLOB,
        )
        made.append((asset, revision))
    return made


@pytest.fixture
def revisions(pg_conn: Conn) -> list[tuple[UUID, UUID]]:
    return _two_revisions(pg_conn)


def test_it_is_the_next_migration() -> None:
    names = sorted(path.name for path in MIGRATIONS.glob("*.sql"))
    assert "0012_extraction_records.sql" in names
    assert "0015_extraction_limits.sql" in names
    assert "0022_extraction_stalls.sql" in names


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
        limits = (5, 5) if reason in ("too_large", "timeout") else (None, None)
        one(pg_conn, LIMITED, BLOB, f"x-{reason}", "failed", reason, None, *limits)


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


MAX_ITEM = 4 * 1024 * 1024 * 1024
DAY = 86_400_000


@pytest.mark.parametrize(
    ("constraint", "status", "reason", "size", "timeout"),
    [
        ("extractions_max_item_bytes_iff_limit", "extracted", None, 5, None),
        ("extractions_timeout_ms_iff_limit", "extracted", None, None, 5),
        ("extractions_max_item_bytes_iff_limit", "failed", "corrupt", 5, None),
        ("extractions_timeout_ms_iff_limit", "failed", "corrupt", None, 5),
        ("extractions_max_item_bytes_iff_limit", "failed", "too_large", None, 5),
        ("extractions_timeout_ms_iff_limit", "failed", "too_large", 5, None),
        ("extractions_max_item_bytes_iff_limit", "failed", "timeout", None, 5),
        ("extractions_timeout_ms_iff_limit", "failed", "timeout", 5, None),
        ("extractions_max_item_bytes_range", "failed", "timeout", 0, 5),
        ("extractions_max_item_bytes_range", "failed", "timeout", MAX_ITEM + 1, 5),
        ("extractions_timeout_ms_range", "failed", "timeout", 5, 0),
        ("extractions_timeout_ms_range", "failed", "timeout", 5, DAY + 1),
    ],
)
def test_each_limit_check(
    pg_conn: Conn,
    constraint: str,
    status: str,
    reason: str | None,
    size: int | None,
    timeout: int | None,
) -> None:
    result = RESULT if status == "extracted" else None
    refused(pg_conn, constraint, LIMITED, BLOB, "fake", status, reason, result, size, timeout)


def test_the_limits_are_in_the_key(pg_conn: Conn) -> None:
    failed = (BLOB, "fake", "failed")
    one(pg_conn, LIMITED, *failed, "corrupt", None, None, None)
    refused(pg_conn, "extractions_key", LIMITED, *failed, "encrypted", None, None, None)
    one(pg_conn, LIMITED, *failed, "too_large", None, MAX_ITEM, DAY)
    refused(pg_conn, "extractions_key", LIMITED, *failed, "timeout", None, MAX_ITEM, DAY)
    one(pg_conn, LIMITED, *failed, "too_large", None, 1, DAY)
    one(pg_conn, LIMITED, *failed, "too_large", None, 1, 1)


def test_old_limit_failures_and_their_links_are_removed(tmp_path: Path) -> None:
    before = tmp_path / "before"
    before.mkdir()
    for path in MIGRATIONS.glob("*.sql"):
        if path.name < "0015":
            shutil.copy(path, before)
    with temporary_database(services.database_url(), migrate=False) as url:
        upgrade(before, url)
        with psycopg.connect(url) as conn:
            made = _two_revisions(conn)
            kept = one(conn, RECORD, BLOB, "fake", "extracted", None, RESULT)
            gone = one(conn, RECORD, BLOB, "other", "failed", "too_large", None)
            one(conn, RECORD, BLOB, "slow", "failed", "timeout", None)
            (asset, revision), (other_asset, other_revision) = made
            conn.execute(LINK.encode(), (revision, asset, "extracted", kept))
            conn.execute(LINK.encode(), (other_revision, other_asset, "failed", gone))
        upgrade(MIGRATIONS, url)
        with psycopg.connect(url) as conn:
            records = conn.execute("SELECT id FROM extractions").fetchall()
            links = conn.execute("SELECT revision_id, extraction_id FROM revision_extractions")
            assert records == [(kept,)]
            assert links.fetchall() == [(revision, kept)]


STALL = (
    "INSERT INTO extraction_stalls (revision_id, asset_id, selection, reason, extractor, "
    "attempts, first_at, last_at) VALUES (%s, %s, 's', %s, %s, %s, now(), now())"
)


@pytest.mark.parametrize(
    ("constraint", "reason", "extractor", "attempts"),
    [
        ("extraction_stalls_reason_check", "corrupt", None, 1),
        ("extraction_stalls_extractor_iff_service", "service_unavailable", None, 1),
        ("extraction_stalls_extractor_iff_service", "blob_missing", "tika", 1),
        ("extraction_stalls_attempts_check", "blob_damaged", None, 0),
    ],
)
def test_each_stall_check(
    pg_conn: Conn,
    revisions: list[tuple[UUID, UUID]],
    constraint: str,
    reason: str,
    extractor: str | None,
    attempts: int,
) -> None:
    asset, revision = revisions[0]
    refused(pg_conn, constraint, STALL, revision, asset, reason, extractor, attempts)


def test_a_stall_names_a_revision_of_its_asset(
    pg_conn: Conn, revisions: list[tuple[UUID, UUID]]
) -> None:
    (asset, _), (_, other) = revisions
    missing = UUID(int=1)
    refused(
        pg_conn, "extraction_stalls_revision_fk", STALL, missing, asset, "blob_missing", None, 1
    )
    refused(
        pg_conn,
        "extraction_stalls_asset_revision_fk",
        STALL,
        other,
        asset,
        "blob_missing",
        None,
        1,
    )


def test_deleting_a_revision_deletes_its_stall(
    pg_conn: Conn, revisions: list[tuple[UUID, UUID]]
) -> None:
    for asset, revision in revisions:
        pg_conn.execute(STALL.encode(), (revision, asset, "blob_missing", None, 1))
    pg_conn.execute("DELETE FROM asset_revisions WHERE id = %s", (revisions[0][1],))
    left = pg_conn.execute("SELECT revision_id FROM extraction_stalls").fetchall()
    assert left == [(revisions[1][1],)]
