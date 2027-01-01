"""The failure record: an item that could not be recorded as the source reported (spec D5, D8, D13).

``record_failed`` is what the engine writes when ``apply_change`` raised a :class:`CatalogError`
for an item that is not a deletion (the item's own savepoint was rolled back first). It does what
``apply_change`` does for a new item, minimally: it creates the asset if it does not exist (with the
path, collection and title the caller gives, an empty title as none, and no canonical URL, which
comes only from a fetched item), records a ``failed`` revision with the reason code when the change
carries a source revision that is not already stored as fetched (that revision becomes the current
one, as every observed revision does), and logs the change's own key with kind ``failed``. If the
asset is deleted, only the log row is written, and nothing revives it.

A key already logged on the asset is a no-op: no second ``failed`` row and no second revision. The
caller records ``error`` evidence (``evidence.record_unreadable``) after this, on every attempt,
so the item is invisible until a good read.

Messages are fixed text; no path, value or database row is ever in them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core import text_policy
from brain.core.catalog import revisions, text_checks
from brain.core.catalog.errors import CatalogError, InvalidInput
from brain.core.catalog.revisions import RevisionInput


@dataclass(frozen=True)
class FailureRecord:
    """``logged`` is False when the key was already logged (a replay): nothing was written."""

    asset_id: UUID
    asset_deleted: bool
    logged: bool


async def record_failed(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    change_key: str,
    *,
    path: str,
    reason: str,
    collection_id: UUID | None = None,
    title: str | None = None,
    source_revision: str | None = None,
) -> FailureRecord:
    """Record that the item could not be recorded; see the module text."""
    text_checks.check(
        (external_id, text_policy.MAX_KEY_BYTES, False),
        (change_key, text_policy.MAX_STORED_KEY_BYTES, False),
        (path, text_policy.MAX_PATH_BYTES, False),
        (title, text_policy.MAX_TITLE_BYTES, True),
        (source_revision, text_policy.MAX_KEY_BYTES, True),
    )
    if not path.strip() or not external_id.strip() or not change_key.strip():
        raise InvalidInput("path, external id and change key must not be blank")
    failed = (
        None if source_revision is None else RevisionInput(source_revision, "failed", reason=reason)
    )
    try:
        async with conn.transaction():
            inserted = await conn.execute(
                "INSERT INTO assets (source_id, collection_id, external_id, path, title) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (source_id, external_id) DO NOTHING",
                (source_id, collection_id, external_id, path, title or None),
            )
            cursor = await conn.execute(
                "SELECT id, deleted_at IS NOT NULL FROM assets "
                "WHERE source_id = %s AND external_id = %s FOR NO KEY UPDATE",
                (source_id, external_id),
            )
            row = await cursor.fetchone()
            assert row is not None  # inserted above, or already there
            asset_id, deleted = UUID(str(row[0])), bool(row[1])
            cursor = await conn.execute(
                "SELECT 1 FROM asset_changes WHERE asset_id = %s AND change_key = %s",
                (asset_id, change_key),
            )
            if await cursor.fetchone() is not None:
                return FailureRecord(asset_id, deleted, False)
            if failed is not None and not deleted:
                revision_id = await revisions.record(conn, asset_id, failed)
                # an asset that was there keeps no title or link of another revision, unless it
                # keeps a text (``docs/work/M12-118.md`` decision 8)
                await conn.execute(
                    "UPDATE assets a SET current_revision_id = r.id, "
                    "title = CASE WHEN %(drop)s AND a.current_revision_id IS DISTINCT FROM r.id "
                    "AND r.crawl_status <> 'fetched' THEN NULL ELSE a.title END, "
                    "canonical_url = CASE WHEN %(drop)s AND a.current_revision_id "
                    "IS DISTINCT FROM r.id AND r.crawl_status <> 'fetched' THEN NULL "
                    "ELSE a.canonical_url END "
                    "FROM asset_revisions r WHERE r.id = %(revision)s AND a.id = %(asset)s",
                    {"drop": not inserted.rowcount, "revision": revision_id, "asset": asset_id},
                )
            await conn.execute(
                "INSERT INTO asset_changes (asset_id, kind, source_revision, change_key) "
                "VALUES (%s, 'failed', %s, %s)",
                (asset_id, source_revision, change_key),
            )
            return FailureRecord(asset_id, deleted, True)
    except psycopg.errors.IntegrityError:
        raise CatalogError("the database rejected the failure record") from None
