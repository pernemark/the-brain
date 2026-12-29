"""The text an item holds as its current one: what a question about an item at rest names
(``docs/work/M12-100.md`` decision 2). Read outside the asset's lock, so it decides nothing."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg


@dataclass(frozen=True)
class Held:
    source_revision: str
    path: str
    content_hash: str


async def of_items(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_ids: Collection[str]
) -> dict[str, Held]:
    """By external id, for the live items whose current revision is ``fetched``. One statement."""
    cursor = await conn.execute(
        "SELECT a.external_id, r.source_revision, a.path, r.content_hash FROM assets a "
        "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
        "AND r.crawl_status = 'fetched' "
        "WHERE a.source_id = %s AND a.external_id = ANY(%s) AND a.deleted_at IS NULL",
        (source_id, list(external_ids)),
    )
    return {row[0]: Held(row[1], row[2], row[3]) for row in await cursor.fetchall()}
