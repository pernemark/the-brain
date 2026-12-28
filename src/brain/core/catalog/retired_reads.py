"""Which items the engine must leave alone because their collection is retired (M12-13).

An operator retires a collection; its items are then invisible to every decision, which
``brain.permissions.evaluator`` alone makes. This module decides nothing about who may see
content: it tells a sync or a reconcile to withhold its writes, so that a retired item is not
fetched, refreshed, restored or moved into a live collection, where it would show again. What is
written for it can only hide it (``docs/work/M12-96.md``).

``hold_of`` classifies one item from the asset the catalog holds and the collection the source
names for it:

* ``HELD``: the stored asset (live, deleted or a tombstone) is in a retired collection, or in one
  whose row cannot be found (unknown means no access, D5); or the catalog holds no live asset and
  the source names a retired collection. Written are an observed deletion (D13) and, for a live
  asset, evidence that takes access away: it counts once the collection is reinstated.
* ``HIDDEN``: the catalog holds a live asset in a live collection or in none, and the source names
  a retired one. The writer records ``error`` evidence, so no older grant stays current.
* ``None``: neither. A collection the source names that has no row yet is a new one, not retired.

Every engine path that writes evidence, a revision or a catalog row for an item asks first, under
the source's checkpoint lock (so the stored collection cannot change) and before it locks the
asset. With ``lock`` the collection rows are locked in ``id`` order to the end of the transaction,
at the strength an upsert of the same row takes later, so a retire or a reinstate either commits
before the check or waits for the write. Without ``lock`` the answer only saves a fetch.

``holds_of`` gives the answers of ``hold_of`` without a lock for many items in one statement, for
items that are not read any more (``docs/work/M05-21.md`` decision 5).

Every statement here is a read.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

import psycopg

Hold = Literal["held", "hidden"]
HELD: Hold = "held"
HIDDEN: Hold = "hidden"

_ASSET = (
    "SELECT collection_id, deleted_at IS NULL FROM assets WHERE source_id = %s AND external_id = %s"
)
_COLLECTIONS = (
    "SELECT id, external_id, retired_at IS NOT NULL FROM collections "
    "WHERE source_id = %s AND (id = %s::uuid OR external_id = %s::text) ORDER BY id"
)
_LOCKED = _COLLECTIONS + " FOR NO KEY UPDATE"
_MANY = (
    "SELECT a.collection_id IS NOT NULL, s.id IS NOT NULL AND s.retired_at IS NULL, "
    "a.id IS NOT NULL AND a.deleted_at IS NULL, n.retired_at IS NOT NULL "
    "FROM unnest(%(items)s::text[], %(named)s::text[]) WITH ORDINALITY AS i(item, named, place) "
    "LEFT JOIN assets a ON a.source_id = %(source)s AND a.external_id = i.item "
    "LEFT JOIN collections s ON s.source_id = %(source)s AND s.id = a.collection_id "
    "LEFT JOIN collections n ON n.source_id = %(source)s AND n.external_id = i.named "
    "ORDER BY i.place"
)


def _hold(*, stored: bool, stored_live: bool, live: bool, named_retired: bool) -> Hold | None:
    """The rule. ``stored``: the asset is in a collection, and ``stored_live``: whose row is there
    and not retired; ``live``: the asset is; ``named_retired``: the collection the source names."""
    if stored and not stored_live:
        return HELD  # retired, or its row is missing
    if named_retired:
        return HIDDEN if live else HELD
    return None


async def hold_of(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    named: str | None,
    *,
    lock: bool,
) -> Hold | None:
    """Whether the item ``external_id``, which the source reports in the collection ``named``
    (an external id; None: it names none), is held, hidden or neither."""
    cursor = await conn.execute(_ASSET, (source_id, external_id))
    asset = await cursor.fetchone()
    stored, live = (None, False) if asset is None else asset
    if stored is None and named is None:
        return None
    query = _LOCKED if lock else _COLLECTIONS
    cursor = await conn.execute(query, (source_id, stored, named))
    rows = await cursor.fetchall()
    return _hold(
        stored=stored is not None,
        stored_live=any(row[0] == stored and not row[2] for row in rows),
        live=live,
        named_retired=any(row[1] == named and row[2] for row in rows),
    )


async def holds_of(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, items: Sequence[tuple[str, str | None]]
) -> list[Hold | None]:
    """``hold_of``, without a lock, for each ``(external id, collection the source names)``, in the
    order given."""
    given = {
        "source": source_id,
        "items": [external_id for external_id, _ in items],
        "named": [named for _, named in items],
    }
    cursor = await conn.execute(_MANY, given)
    return [
        _hold(stored=row[0], stored_live=row[1], live=row[2], named_retired=row[3])
        for row in await cursor.fetchall()
    ]
