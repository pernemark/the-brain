"""The history a source says each of its collections is in (``docs/work/M12-106.md`` decisions 9,
10 and 12).

``collections.history`` is what the last run named; ``history_listed`` the one at the last
reconcile that ended whole. A stored name never goes back to null, a name that is the same writes
no row, and no row of an item is written here: what an older revision's link gives is decided
where it is read (``brain.permissions.revision_facts``). The caller holds the source's checkpoint
lock.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

# A collection's first history counts as listed: a new collection is no reason for a reconcile.
_LISTED = "history_listed = CASE WHEN history IS NULL THEN %(history)s ELSE history_listed END"


async def of_source(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> dict[str, str]:
    """The stored name of each collection that has one, by external id."""
    cursor = await conn.execute(
        "SELECT external_id, history FROM collections WHERE source_id = %s AND history IS NOT NULL",
        (source_id,),
    )
    return {str(external_id): str(history) for external_id, history in await cursor.fetchall()}


async def name_in_batch(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str, history: str
) -> None:
    """Store what a sync's batch names; a collection the catalog does not know is made first."""
    await conn.execute(
        "INSERT INTO collections (source_id, external_id, name, history, history_listed) "
        "VALUES (%(source)s, %(collection)s, %(collection)s, %(history)s, %(history)s) "
        "ON CONFLICT (source_id, external_id) DO UPDATE SET history = %(history)s, "
        "history_listed = CASE WHEN collections.history IS NULL THEN %(history)s "
        "ELSE collections.history_listed END "
        "WHERE collections.history IS DISTINCT FROM %(history)s",
        {"source": source_id, "collection": external_id, "history": history},
    )


async def name_as_listed(
    conn: psycopg.AsyncConnection[Any], collection_id: UUID, history: str, before: str | None
) -> None:
    """Store what a reconcile's listing names, only where the stored name is still ``before``, the
    one of its snapshot: names have no order, and a sync may have stored a newer one since."""
    await conn.execute(
        f"UPDATE collections SET history = %(history)s, {_LISTED} WHERE id = %(id)s "
        "AND history IS NOT DISTINCT FROM %(before)s::text "
        "AND history IS DISTINCT FROM %(history)s",
        {"id": collection_id, "history": history, "before": before},
    )


async def listed_whole(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, names: Mapping[str, str]
) -> None:
    """A reconcile ended whole with these names, by external id."""
    for external_id, history in sorted(names.items()):
        await conn.execute(
            "UPDATE collections SET history_listed = %s WHERE source_id = %s "
            "AND external_id = %s AND history_listed IS DISTINCT FROM %s",
            (history, source_id, external_id, history),
        )


async def unlisted(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Whether a collection that is not retired has another history than at the last whole
    reconcile."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM collections WHERE source_id = %s AND retired_at IS NULL "
        "AND history IS DISTINCT FROM history_listed)",
        (source_id,),
    )
    row = await cursor.fetchone()
    assert row is not None
    return bool(row[0])
