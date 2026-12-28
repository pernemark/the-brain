"""The SQL of the extract job: pending revisions, extraction records and revision links.

Every function takes an open connection and runs its statements in one short transaction of its own.
``extractions`` rows are only inserted, never changed. A record whose result blob has no
``content_objects`` row is *lost* (M07-10): a revision that links it is pending again. So is one
whose link the index job has marked (M12-92): a result can be gone or damaged while its row stays. A
``too_large`` or ``timeout`` failure depends on the deployment's limits, so its row holds the limits
that applied; no other row does. A link is written only while its asset is live and the revision is
still its current ``fetched`` revision (spec D2), checked by the writing statement itself; writing
it removes the revision's stall. No function takes a content hash from outside the package's own
catalog reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.extraction import extraction_stalls


@dataclass(frozen=True, slots=True)
class Pending:
    """A current fetched revision of a live asset, with the selection of its link, if any, whether
    the result it links is lost, and its stall, if it has one."""

    revision_id: UUID
    asset_id: UUID
    content_hash: str = field(repr=False)
    media_type: str | None = field(repr=False)
    selection: str | None
    lost: bool = False
    stall_selection: str | None = None
    stall_attempts: int | None = None
    stalled_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RecordKey:
    """The key of an extraction record: M07-1's idempotency key."""

    content_hash: str = field(repr=False)
    media_type: str
    extractor: str
    extractor_version: str


@dataclass(frozen=True, slots=True)
class Limits:
    """The deployment limits an attempt runs under."""

    max_item_bytes: int
    timeout_ms: int


LIMIT_REASONS = ("too_large", "timeout")
# The selection of a link whose result the index job could not read. No candidates make this one.
LOST = "lost"


@dataclass(frozen=True, slots=True)
class StoredRecord:
    id: UUID
    status: str
    reason: str | None
    result_hash: str | None = field(repr=False)
    lost: bool


_SOURCE_ENABLED = "SELECT enabled FROM sources WHERE id = %s"
_GONE = "NOT EXISTS (SELECT 1 FROM content_objects c WHERE c.content_hash = e.result_hash)"
_PAGE = (
    "SELECT r.id, a.id, r.content_hash, r.media_type, l.selection, "
    f"coalesce(l.outcome = 'extracted' AND {_GONE}, false), "
    "s.selection, s.attempts, s.last_at "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
    "LEFT JOIN extractions e ON e.id = l.extraction_id "
    "LEFT JOIN extraction_stalls s ON s.revision_id = r.id "
    "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched' "
    "AND (%(after)s::uuid IS NULL OR r.id > %(after)s) "
    "ORDER BY r.id LIMIT %(limit)s"
)
# A record without limits holds under any limits; else only one made under these.
_FIND = (
    f"SELECT id, status, reason, result_hash, result_hash IS NOT NULL AND {_GONE} "
    "FROM extractions e WHERE content_hash = %s AND media_type = %s "
    "AND extractor = %s AND extractor_version = %s "
    "AND (max_item_bytes IS NULL OR (max_item_bytes = %s AND timeout_ms = %s)) "
    "ORDER BY max_item_bytes NULLS FIRST LIMIT 1"
)
_INSERT = (
    "INSERT INTO extractions (content_hash, media_type, extractor, extractor_version, status, "
    "reason, result_hash, max_item_bytes, timeout_ms, pages_without_text) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT ON CONSTRAINT extractions_key DO NOTHING"
)
_SIZE = "SELECT size FROM content_objects WHERE content_hash = %s"
_LINK = (
    "INSERT INTO revision_extractions (revision_id, asset_id, selection, outcome, extraction_id) "
    "SELECT r.id, a.id, %(selection)s, %(outcome)s, %(extraction)s::uuid "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE a.id = %(asset)s AND a.deleted_at IS NULL AND r.id = %(revision)s "
    "AND r.crawl_status = 'fetched' "
    "ON CONFLICT (revision_id) DO UPDATE SET selection = EXCLUDED.selection, "
    "outcome = EXCLUDED.outcome, extraction_id = EXCLUDED.extraction_id, updated_at = now()"
)
_MARK_LOST = (
    "UPDATE revision_extractions SET selection = %s, updated_at = now() "
    "WHERE revision_id = %s AND extraction_id = %s"
)


async def source_enabled(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """False for a source that is disabled or does not exist."""
    async with conn.transaction():
        row = await (await conn.execute(_SOURCE_ENABLED, (source_id,))).fetchone()
    return row is not None and row[0] is True


async def revision_page(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, after: UUID | None, limit: int
) -> list[Pending]:
    """The next current fetched revisions of the source's live assets, by revision id."""
    params = {"source": source_id, "after": after, "limit": limit}
    async with conn.transaction():
        rows = await (await conn.execute(_PAGE, params)).fetchall()
    return [Pending(*row) for row in rows]


def _lookup(key: RecordKey, limits: Limits) -> tuple[object, ...]:
    return (
        key.content_hash,
        key.media_type,
        key.extractor,
        key.extractor_version,
        limits.max_item_bytes,
        limits.timeout_ms,
    )


async def find(
    conn: psycopg.AsyncConnection[Any], key: RecordKey, limits: Limits
) -> StoredRecord | None:
    """The record that answers for the key under ``limits``, if there is one."""
    async with conn.transaction():
        row = await (await conn.execute(_FIND, _lookup(key, limits))).fetchone()
    return None if row is None else StoredRecord(*row)


async def insert(
    conn: psycopg.AsyncConnection[Any],
    key: RecordKey,
    limits: Limits,
    *,
    reason: str | None,
    result_hash: str | None,
    pages_without_text: int | None = None,
) -> StoredRecord:
    """Add the record (``failed`` with a reason, else ``extracted``) and return the row under the
    key: the one already there if another worker was first."""
    params = (key.content_hash, key.media_type, key.extractor, key.extractor_version)
    status = "extracted" if reason is None else "failed"
    applied: tuple[int | None, int | None] = (None, None)
    if reason in LIMIT_REASONS:
        applied = (limits.max_item_bytes, limits.timeout_ms)
    async with conn.transaction():
        values = (*params, status, reason, result_hash, *applied, pages_without_text)
        await conn.execute(_INSERT, values)
        row = await (await conn.execute(_FIND, _lookup(key, limits))).fetchone()
    assert row is not None  # inserted above, or committed by the other writer
    return StoredRecord(*row)


async def blob_size(conn: psycopg.AsyncConnection[Any], content_hash: str) -> int | None:
    """The size the content store's ledger records for a blob, or ``None`` with no row."""
    async with conn.transaction():
        row = await (await conn.execute(_SIZE, (content_hash,))).fetchone()
    return None if row is None else int(row[0])


async def write_link(
    conn: psycopg.AsyncConnection[Any],
    pending: Pending,
    *,
    selection: str,
    outcome: str,
    extraction_id: UUID | None,
) -> None:
    """Link the revision to its outcome; nothing is written if it stopped being current."""
    params = {
        "asset": pending.asset_id,
        "revision": pending.revision_id,
        "selection": selection,
        "outcome": outcome,
        "extraction": extraction_id,
    }
    async with conn.transaction():
        await conn.execute(_LINK, params)
        await conn.execute(extraction_stalls.DELETE, (pending.revision_id,))


async def mark_lost(
    conn: psycopg.AsyncConnection[Any], revision_id: UUID, extraction_id: UUID
) -> None:
    """Make the revision pending: the result of the record its link names cannot be read. Nothing
    is written if the link names another record by now."""
    async with conn.transaction():
        await conn.execute(_MARK_LOST, (LOST, revision_id, extraction_id))
