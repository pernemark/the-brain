"""Under which name items are stored (``docs/work/M12-118.md``): the path, title and link of the
asset, and the source revision and crawl status of its current revision. A read, which decides
nothing about who may see content."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

import psycopg

from brain.core.name_calc import Name, Stored


async def of_items(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_ids: Collection[str]
) -> dict[str, Stored]:
    """By external id, for the assets there are, deleted ones too. One statement."""
    cursor = await conn.execute(
        "SELECT a.external_id, a.path, a.title, a.canonical_url, r.source_revision, "
        "r.crawl_status, a.deleted_at IS NULL FROM assets a "
        "LEFT JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
        "WHERE a.source_id = %s AND a.external_id = ANY(%s)",
        (source_id, list(external_ids)),
    )
    return {
        row[0]: Stored(Name(row[1], row[2], row[3], row[4]), row[5], row[6])
        for row in await cursor.fetchall()
    }
