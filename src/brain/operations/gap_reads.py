"""What extraction and indexing left out of one source, per collection (M12-3 decision 6).

The one module of ``brain.operations`` that may name ``assets`` and ``asset_revisions``
(``tests/operations/test_operations_sql.py``). It reads ids, ``source_id``, ``collection_id``,
``deleted_at``, ``current_revision_id`` and ``crawl_status`` of them, nothing else but
``external_id``, which a statement compares and never gives (M08-31 decision 3), and gives
numbers and fixed codes only. Unfiltered, so for operators only. The caller supplies the snapshot.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from brain.operations.gap_calc import (
    LEFT_OUT,
    NO_ARCHIVE,
    NOT_SERVED,
    WAITING,
    CodeGroup,
    FetchedGroup,
)
from brain.operations.read_snapshot import Connection
from brain.search.code_items_policy import CONNECTOR_TYPE

# Live items whose current revision was fetched, grouped by what was made of that revision. Every
# joined table has at most one row for an item, so each item is in exactly one group. The two codes
# come from closed lists that the tables check.
FETCHED: Final = (
    "SELECT a.collection_id, l.outcome, x.reason, "
    "coalesce(e.revision_id = r.id, false) AS entry_is_current, "
    "CASE WHEN e.revision_id = r.id THEN e.reason END AS incomplete, count(*), "
    "coalesce(x.pages_without_text > 0, false) AS textless "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN revision_extractions l ON l.revision_id = r.id "
    "LEFT JOIN extractions x ON x.id = l.extraction_id "
    "LEFT JOIN search_index_entries e ON e.asset_id = a.id "
    "WHERE a.source_id = %s AND a.deleted_at IS NULL "
    "GROUP BY 1, 2, 3, 4, 5, 7"
)

# Live files of repositories whose current revision was fetched, and what the newest manifest of
# their repository says of them. The external id tells a file from a commit or an issue, and names
# its repository, as for the code index job. The first condition is answered once: for a source of
# another type nothing is read. A manifest has one row for a file, so each file is counted once.
CODE: Final = (
    "WITH newest AS MATERIALIZED (SELECT DISTINCT ON (repo_key) repo_key, snapshot, unserved, "
    "waited FROM code_index_snapshots WHERE source_id = %(source)s "
    "ORDER BY repo_key, created_at DESC, snapshot), "
    "files AS (SELECT a.collection_id, CASE WHEN n.snapshot IS NULL THEN %(no_archive)s "
    "WHEN f.asset_id IS NULL THEN %(left_out)s WHEN n.unserved > 0 THEN %(not_served)s "
    "WHEN n.waited THEN %(waiting)s END AS code "
    "FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "AND r.crawl_status = 'fetched' "
    "LEFT JOIN newest n ON n.repo_key = 'r' || split_part(a.external_id, '/', 2) "
    "LEFT JOIN code_index_files f ON f.source_id = %(source)s AND f.repo_key = n.repo_key "
    "AND f.snapshot = n.snapshot AND f.asset_id = a.id AND f.revision_id = r.id "
    "WHERE (SELECT s.connector_type = %(type)s FROM sources s WHERE s.id = %(source)s) "
    "AND a.source_id = %(source)s AND a.deleted_at IS NULL "
    "AND a.external_id ~ '^repo/[1-9][0-9]{0,18}/file/') "
    "SELECT collection_id, code, count(*) FROM files WHERE code IS NOT NULL GROUP BY 1, 2"
)
_CODES: Final = {
    "no_archive": NO_ARCHIVE,
    "left_out": LEFT_OUT,
    "not_served": NOT_SERVED,
    "waiting": WAITING,
    "type": CONNECTOR_TYPE,
}


async def fetched_groups(
    conn: Connection, source_id: UUID
) -> dict[UUID | None, list[FetchedGroup]]:
    """The groups of each collection (None: the items without one)."""
    found: dict[UUID | None, list[FetchedGroup]] = {}
    cursor = await conn.execute(FETCHED.encode(), (source_id,))
    for collection_id, *group in await cursor.fetchall():
        found.setdefault(collection_id, []).append(FetchedGroup(*group))
    return found


async def code_groups(conn: Connection, source_id: UUID) -> dict[UUID | None, list[CodeGroup]]:
    """The files that code search does not have, by collection and code; empty for a source of
    another type than the code index's."""
    found: dict[UUID | None, list[CodeGroup]] = {}
    cursor = await conn.execute(CODE.encode(), {**_CODES, "source": source_id})
    for collection_id, *group in await cursor.fetchall():
        found.setdefault(collection_id, []).append(CodeGroup(*group))
    return found


async def collection_items(conn: Connection, collection_id: UUID) -> int:
    """How many live items the collection has: what a person is told before it is retired or taken
    back (``docs/work/M13-25.md`` decision 3)."""
    cursor = await conn.execute(
        "SELECT count(*) FROM assets WHERE collection_id = %s AND deleted_at IS NULL",
        (collection_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        raise LookupError("no row")
    return int(row[0])
