"""Read the known items of one source for its connector's view (``docs/work/M04-15.md``).

Read-only, and every statement is conditioned on the source id. The latest change of an asset is by
``asset_changes.seq`` (``observed_at`` is the same for a whole transaction); ``ignored`` rows are
not changes of the asset, a ``failed`` row counts. The live page is ordered and compared under
``COLLATE "C"``, which on UTF-8 is code-point order, and uses ``assets_source_live_external_idx``.

The evidence digests of the live items of a read come from a second statement on the same connection
(``evidence.granting_digests``, the only module here that names the evidence table). A write between
the two can only make the pair one write old, which the connector's next pass sees.

This module decides nothing about who may see content.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import evidence
from brain.core.connector_known import KnownItem

_SELECT = (
    "SELECT a.external_id, a.path, a.deleted_at IS NOT NULL, r.source_revision, c.change_key, a.id "
    "FROM assets a "
    "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status <> 'removed' "
    "LEFT JOIN LATERAL (SELECT l.change_key FROM asset_changes l "
    "WHERE l.asset_id = a.id AND l.kind <> 'ignored' ORDER BY l.seq DESC LIMIT 1) c ON true "
)
_LOOKUP = _SELECT + "WHERE a.source_id = %s AND a.external_id = ANY(%s)"
_FIRST = (
    _SELECT + "WHERE a.source_id = %s AND a.deleted_at IS NULL "
    'ORDER BY a.external_id COLLATE "C" LIMIT %s'
)
_AFTER = (
    _SELECT + "WHERE a.source_id = %s AND a.deleted_at IS NULL "
    'AND a.external_id COLLATE "C" > %s ORDER BY a.external_id COLLATE "C" LIMIT %s'
)


async def _items(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, rows: list[tuple[Any, ...]]
) -> tuple[KnownItem, ...]:
    # Only live items are asked for: a deleted item keeps its evidence row and has no digest.
    live = [row[5] for row in rows if not row[2]]
    digests = await evidence.granting_digests(conn, source_id, live) if live else {}
    return tuple(
        KnownItem(row[0], row[1], row[2], row[3], row[4], digests.get(row[5])) for row in rows
    )


async def lookup(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_ids: Sequence[str]
) -> dict[str, KnownItem]:
    """Each of ``external_ids`` the source holds, live or deleted."""
    cursor = await conn.execute(_LOOKUP, (source_id, list(external_ids)))
    items = await _items(conn, source_id, await cursor.fetchall())
    return {item.external_id: item for item in items}


async def live_after(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, after: str | None, limit: int
) -> tuple[KnownItem, ...]:
    """The source's live items after ``after`` (None: from the start), at most ``limit``."""
    if after is None:
        cursor = await conn.execute(_FIRST, (source_id, limit))
    else:
        cursor = await conn.execute(_AFTER, (source_id, after, limit))
    return await _items(conn, source_id, await cursor.fetchall())
