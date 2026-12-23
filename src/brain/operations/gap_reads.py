"""What extraction and indexing left out of one source, per collection (M12-3 decision 6).

The one module of ``brain.operations`` that may name ``assets`` and ``asset_revisions``
(``tests/operations/test_operations_sql.py``). It reads ids, ``source_id``, ``collection_id``,
``deleted_at``, ``current_revision_id`` and ``crawl_status`` of them, nothing else, and gives
numbers and fixed codes only. Unfiltered, so for operators only. The caller supplies the snapshot.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from brain.operations.gap_calc import FetchedGroup
from brain.operations.read_snapshot import Connection

# Live items whose current revision was fetched, grouped by what was made of that revision. Every
# joined table has at most one row for an item, so each item is in exactly one group. The two codes
# come from closed lists that the tables check.
FETCHED: Final = (
    "SELECT a.collection_id, l.outcome, x.reason, "
    "coalesce(e.revision_id = r.id, false) AS entry_is_current, "
    "CASE WHEN e.revision_id = r.id THEN e.reason END AS incomplete, count(*) "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
    "LEFT JOIN extractions x ON x.id = l.extraction_id "
    "LEFT JOIN search_index_entries e ON e.asset_id = a.id "
    "WHERE a.source_id = %s AND a.deleted_at IS NULL "
    "GROUP BY 1, 2, 3, 4, 5"
)


async def fetched_groups(
    conn: Connection, source_id: UUID
) -> dict[UUID | None, list[FetchedGroup]]:
    """The groups of each collection (None: the items without one)."""
    found: dict[UUID | None, list[FetchedGroup]] = {}
    cursor = await conn.execute(FETCHED.encode(), (source_id,))
    for collection_id, *group in await cursor.fetchall():
        found.setdefault(collection_id, []).append(FetchedGroup(*group))
    return found
