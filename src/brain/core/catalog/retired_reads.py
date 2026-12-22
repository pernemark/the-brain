"""Which items the engine must leave alone because their collection is retired (M12-13).

An operator retires a collection; its items are then invisible to every decision, which
``brain.permissions.evaluator`` alone makes. This module decides nothing about who may see
content: it tells a sync or a reconcile to withhold its writes, so that a retired item is not
fetched, refreshed, restored or moved into a live collection, where it would show again.

``hold_of`` classifies one item from the asset the catalog holds and the collection the source
names for it:

* ``HELD``: the stored asset (live, deleted or a tombstone) is in a retired collection, or in one
  whose row cannot be found (unknown means no access, D5); or the catalog holds no live asset and
  the source names a retired collection. Nothing is written but an observed deletion (D13).
* ``HIDDEN``: the catalog holds a live asset in a live collection or in none, and the source names
  a retired one. The writer records ``error`` evidence, so no older grant stays current.
* ``None``: neither. A collection the source names that has no row yet is a new one, not retired.

Every engine path that writes evidence, a revision or a catalog row for an item asks first, under
the source's checkpoint lock (so the stored collection cannot change) and before it locks the
asset. With ``lock`` the collection rows are locked in ``id`` order to the end of the transaction,
at the strength an upsert of the same row takes later, so a retire or a reinstate either commits
before the check or waits for the write. Without ``lock`` the answer only saves a fetch.

Every statement here is a read.
"""

from __future__ import annotations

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
    if stored is not None and not any(row[0] == stored and not row[2] for row in rows):
        return HELD  # retired, or its row is missing
    if any(row[1] == named and row[2] for row in rows):
        return HIDDEN if live else HELD
    return None
