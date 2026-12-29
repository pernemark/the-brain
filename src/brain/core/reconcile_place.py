"""The collection a reconcile lists for an item whose new content it does not write, written alone:
the store refused it (``docs/work/M12-95.md``), or a rate limit left the item unread or its
question open (``docs/work/M12-113.md``). Retiring that collection then hides the item at once."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog.snapshot import AssetState
from brain.core.item_writes import set_collection
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Unit, Writer


async def place(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, current: AssetState | None
) -> None:
    """``current`` is the locked asset of ``unit``, which the retired check was asked about before.
    Nothing is written for an item that is not live, is in the listed collection already, or that
    a sync has placed since the snapshot (``reconcile_unit.leave_place``)."""
    assert unit.item is not None
    named = unit.item.collection_id
    collection = w.collections.get(named or "")
    if collection is None or current is None or not current.live or named == current.collection:
        return
    await set_collection(conn, current.id, collection, read_clock(w.env.clock))
