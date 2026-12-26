"""Which items of a source have lost their stored content, as far as the database knows it
(``docs/work/M12-93.md`` decisions 1 and 2, and the amendment), for a reconcile, which fetches them
again.

**Lost** is a live item whose current revision is ``fetched`` and of which one holds:

* ``content_objects`` has no row for its content: the bucket check found the object gone and has
  deleted the row;
* its revision has an extraction stall ``blob_missing`` or ``blob_damaged``, met at or after the
  last ``put`` of the content: a job had to read the object and could not. The other reasons say
  nothing about it.

**Why a stall counts only until the next ``put``:** it ends with the ``extract`` job after a run
that succeeded. Without the comparison each attempt of a run would fetch again what the attempt
before has healed: with a source that limits its requests no attempt may ever end, and a healed item
whose second fetch fails would be hidden. Both times are ``now()`` of the database. A ``put`` that
failed after it made the row young costs one round: the next extraction meets the loss again.

**The store is not asked,** so a loss that neither of the two shows is not in the answer: an object
that is gone while its row is there and nothing had to read it, and a damaged one of an item that
was extracted before.

This module decides nothing about who may see content.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import pieces

# Both joins are by a primary key, so an item is in the answer once.
_LOST = (
    "SELECT a.id FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "LEFT JOIN content_objects c ON c.content_hash = r.content_hash "
    "LEFT JOIN extraction_stalls t ON t.revision_id = r.id "
    "AND t.reason IN ('blob_missing', 'blob_damaged') "
    "WHERE a.source_id = %s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched' "
    "AND (c.content_hash IS NULL OR t.last_at >= c.stored_at)"
)


async def of_source(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> set[UUID]:
    """The asset ids of the source's lost items, read in one statement and built in pieces."""
    cursor = await conn.execute(_LOST, (source_id,))
    return set(await pieces.mapped(cursor, lambda row: (row[0], None)))
