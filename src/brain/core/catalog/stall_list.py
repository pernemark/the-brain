"""The extraction stalls of current revisions of live items, page by page, for operator code
(``docs/work/M13-20.md`` decision 1; what a stall is: ``docs/developer-commands.md``, "Extraction
stalls").

**Operator-only and unfiltered**: it says which source has them and which revision, whatever the
caller may see, so only ``brain.operations`` and ``brain.testing`` import it (architecture rule
``source-overview``). Of the item it gives nothing: no id, title, path, external id, link or hash.
The id of the revision is given because the repair needs it, and says nothing by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog.errors import InvalidInput

__all__ = ["MAX_STALLS", "Stall", "stalls"]

MAX_STALLS = 501  # a page of 500, and one that says whether another follows

# The query of the documentation, in the order of the primary key, so that a page reads no more
# than it needs. A stall can outlive what it is about: an item that was deleted, a revision that is
# no longer the current one, and one that was not fetched are left out.
_STALLS = (
    "SELECT s.id, s.name, t.revision_id, t.reason, t.extractor, t.attempts, t.first_at, t.last_at "
    "FROM extraction_stalls t "
    "JOIN assets a ON a.id = t.asset_id AND a.current_revision_id = t.revision_id "
    "JOIN asset_revisions r ON r.id = t.revision_id "
    "JOIN sources s ON s.id = a.source_id "
    "WHERE a.deleted_at IS NULL AND r.crawl_status = 'fetched' "
    "AND (%(after)s::uuid IS NULL OR t.revision_id > %(after)s) "
    "AND (%(source)s::uuid IS NULL OR a.source_id = %(source)s) "
    "ORDER BY t.revision_id LIMIT %(limit)s"
)


@dataclass(frozen=True, repr=False)
class Stall:
    """One revision that was set aside. ``reason`` is one of four codes; ``extractor`` is the
    adapter whose service could not be used, or None."""

    source_id: UUID
    source_name: str
    revision_id: UUID
    reason: str
    extractor: str | None
    attempts: int
    first_at: datetime
    last_at: datetime

    def __repr__(self) -> str:
        return "<Stall>"


async def stalls(
    conn: psycopg.AsyncConnection[Any],
    *,
    source_id: UUID | None = None,
    after: UUID | None = None,
    limit: int,
) -> list[Stall]:
    """At most ``limit`` (1 to :data:`MAX_STALLS`) stalls, of one source or of all, whose revision
    id comes after ``after``, in the order of that id."""
    if type(limit) is not int or not 1 <= limit <= MAX_STALLS:
        raise InvalidInput(f"the number of stalls must be from 1 to {MAX_STALLS}")
    asked = {"source": source_id, "after": after, "limit": limit}
    cursor = await conn.execute(_STALLS, asked)
    return [Stall(*row) for row in await cursor.fetchall()]
