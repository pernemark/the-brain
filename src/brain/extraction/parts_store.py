"""The SQL of the parts of stored results: the rows of a record, the records that need a set, and
the writing of one (``docs/work/M07-13.md`` decisions 2, 3 and 6).

The rows of a record are written in one transaction, after all of their blobs: a set is there whole
or not at all. No column holds text or an anchor. **These reads decide no access.**
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

_ROWS = (
    "SELECT kind, position, format, part_hash FROM extraction_parts WHERE extraction_id = %s "
    "ORDER BY kind, position"
)
# The records over the lower bound that a fetched revision of a live asset of the source uses, an
# older revision too, without a set of the present format or with a part the ledger does not know.
_WANTED = (
    "WITH used AS ("
    "SELECT DISTINCT e.id, e.result_hash, c.size FROM assets a "
    "JOIN asset_revisions r ON r.asset_id = a.id "
    "JOIN revision_extractions l ON l.revision_id = r.id "
    "JOIN extractions e ON e.id = l.extraction_id "
    "JOIN content_objects c ON c.content_hash = e.result_hash::char(64) "
    "WHERE a.source_id = %(source)s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched' "
    "AND e.status = 'extracted' AND c.size > %(over)s) "
    "SELECT u.id, u.result_hash, u.size FROM used u "
    "WHERE NOT EXISTS (SELECT 1 FROM extraction_parts p "
    "WHERE p.extraction_id = u.id AND p.format = %(format)s) "
    "OR EXISTS (SELECT 1 FROM extraction_parts p WHERE p.extraction_id = u.id "
    "AND NOT EXISTS "
    "(SELECT 1 FROM content_objects o WHERE o.content_hash = p.part_hash::char(64))) "
    "ORDER BY u.id"
)
_NEW = (
    "unnest(%(kinds)s::text[], %(positions)s::integer[], %(formats)s::smallint[], "
    "%(hashes)s::text[]) AS n (kind, position, format, part_hash)"
)
_DELETE = (
    "DELETE FROM extraction_parts p WHERE p.extraction_id = %(extraction)s AND NOT EXISTS ("
    f"SELECT 1 FROM {_NEW} WHERE n.kind = p.kind AND n.position = p.position "
    "AND n.format = p.format AND n.part_hash = p.part_hash)"
)
# Two jobs with one record make the same set: the second waits at the first row and adds nothing.
_INSERT = (
    "INSERT INTO extraction_parts (extraction_id, kind, position, format, part_hash) "
    f"SELECT %(extraction)s, n.kind, n.position, n.format, n.part_hash FROM {_NEW} "
    "ON CONFLICT DO NOTHING"
)


async def rows_of(
    conn: psycopg.AsyncConnection[Any], extraction_id: UUID
) -> list[tuple[str, int, int, str]]:
    """The rows of the record, as (kind, position, format, part hash)."""
    return await (await conn.execute(_ROWS, (extraction_id,))).fetchall()


async def wanted(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, over: int, format: int
) -> list[tuple[UUID, str, int]]:
    """The records of the source, by id, that need a set, as (id, result hash, stored size)."""
    params = {"source": source_id, "over": over, "format": format}
    async with conn.transaction():
        return await (await conn.execute(_WANTED, params)).fetchall()


async def write(
    conn: psycopg.AsyncConnection[Any],
    extraction_id: UUID,
    format: int,
    parts: list[tuple[str, int, str]],
) -> bool:
    """Make ``parts``, as (kind, position, part hash), the set of the record; ``False`` if the
    record is gone by now, and then nothing is written.

    Rows that differ from the new ones, of an old format, are deleted before the record is locked
    by the first insert. A purge of the record at that moment can deadlock with this: the attempt
    of one of the two fails and is made again, and no text is left. The worker has no right to lock
    the record first. It cannot happen before there is a second ``PARTS_FORMAT``."""
    ordered = sorted(parts)
    params = {
        "extraction": extraction_id,
        "kinds": [kind for kind, _, _ in ordered],
        "positions": [position for _, position, _ in ordered],
        "formats": [format] * len(ordered),
        "hashes": [part_hash for _, _, part_hash in ordered],
    }
    try:
        async with conn.transaction():
            await conn.execute(_DELETE, params)
            await conn.execute(_INSERT, params)
    except psycopg.errors.ForeignKeyViolation:
        return False
    return True
