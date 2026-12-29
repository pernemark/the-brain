"""The collection a reconcile lists for an item whose new content it does not write, written alone:
the store refused it (``docs/work/M12-95.md``), or a rate limit left the item unread or its
question open (``docs/work/M12-113.md``). Retiring that collection then hides the item at once.

The write makes the next attempt see an item that has not moved, so at a limit the coverage is
written as that attempt would have written it: of a listing that says ``skipped``, which is not
fetched and would not be written again, its outcome; else ``item_writes.left_step``."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core import coverage_policy as policy
from brain.core.catalog.snapshot import AssetState
from brain.core.item_writes import AS_IT_WAS, NEWER, left_step, set_collection
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Unit, Writer


async def place(
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    unit: Unit,
    current: AssetState | None,
    *,
    limited: bool = True,
) -> None:
    """``current`` is the locked asset of ``unit``, which the retired check was asked about before.
    Nothing is written for an item that is not live, is in the listed collection already, or that
    a sync has placed since the snapshot (``reconcile_unit.leave_place``)."""
    assert unit.item is not None
    named = unit.item.collection_id
    collection = w.collections.get(named or "")
    if collection is None or current is None or not current.live or named == current.collection:
        return
    step = _step(unit, current) if limited else NEWER
    await set_collection(conn, current.id, collection, read_clock(w.env.clock), step)


def _step(unit: Unit, current: AssetState) -> policy.Step:
    item = unit.item
    assert item is not None
    if item.status != "skipped":
        return left_step(current.coverage)
    reason = item.reason
    if reason is None or not policy.reason_ok(reason):
        return AS_IT_WAS
    return policy.Step(policy.SKIPPED, reason)
