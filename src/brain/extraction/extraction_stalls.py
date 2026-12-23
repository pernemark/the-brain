"""The SQL of the stalls: revisions the extract job set aside (M07-10 decisions 1, 3 and 4).

Every function takes an open connection and runs its statements in one short transaction of its own;
``DELETE`` is also run by ``extraction_store.write_link``, in the transaction that writes a link. A
stall holds ids, a fixed reason code and counts, never a hash, a path, a title or exception text.
The pending revisions, with their stalls, are read by ``extraction_store.revision_page``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

DELETE = "DELETE FROM extraction_stalls WHERE revision_id = %s"
# Written only while the revision is the current fetched one of a live asset. Another selection
# starts the count again.
_RECORD = (
    "INSERT INTO extraction_stalls AS s "
    "(revision_id, asset_id, selection, reason, extractor, attempts, first_at, last_at) "
    "SELECT r.id, a.id, %(selection)s, %(reason)s, %(extractor)s::text, 1, now(), now() "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE a.id = %(asset)s AND a.deleted_at IS NULL AND r.id = %(revision)s "
    "AND r.crawl_status = 'fetched' "
    "ON CONFLICT (revision_id) DO UPDATE SET "
    "attempts = CASE WHEN s.selection = EXCLUDED.selection THEN s.attempts + 1 ELSE 1 END, "
    "first_at = CASE WHEN s.selection = EXCLUDED.selection THEN s.first_at "
    "ELSE EXCLUDED.first_at END, "
    "selection = EXCLUDED.selection, reason = EXCLUDED.reason, "
    "extractor = EXCLUDED.extractor, last_at = EXCLUDED.last_at "
    "RETURNING attempts"
)
_CLEAR_OBSOLETE = (
    "DELETE FROM extraction_stalls s USING assets a, asset_revisions r "
    "WHERE a.id = s.asset_id AND r.id = s.revision_id AND a.source_id = %s "
    "AND (a.deleted_at IS NOT NULL OR a.current_revision_id IS DISTINCT FROM s.revision_id "
    "OR r.crawl_status <> 'fetched')"
)


async def record(
    conn: psycopg.AsyncConnection[Any],
    *,
    asset_id: UUID,
    revision_id: UUID,
    selection: str,
    reason: str,
    extractor: str | None,
) -> int | None:
    """Write the stall and return its attempts; ``None``, with nothing written, if the revision
    stopped being current. ``extractor`` is given exactly for ``service_unavailable``."""
    params = {
        "asset": asset_id,
        "revision": revision_id,
        "selection": selection,
        "reason": reason,
        "extractor": extractor,
    }
    async with conn.transaction():
        row = await (await conn.execute(_RECORD, params)).fetchone()
    return None if row is None else int(row[0])


async def clear(conn: psycopg.AsyncConnection[Any], revision_id: UUID) -> None:
    """Remove the stall of a revision that is no longer pending."""
    async with conn.transaction():
        await conn.execute(DELETE, (revision_id,))


async def clear_obsolete(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> None:
    """Remove the source's stalls of revisions that are no longer the current fetched revision of
    a live asset."""
    async with conn.transaction():
        await conn.execute(_CLEAR_OBSOLETE, (source_id,))
