"""What a reconcile gathers for one listed item before its write transaction, as a ``Unit``.

No database connection is held while the connector is asked. The order of the items and what a rate
limit does to a run are ``brain.core.reconcile``'s.
"""

from __future__ import annotations

from collections.abc import Sequence

from brain.core.catalog import retired_reads
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import Source
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.item_reads import ERROR, GONE, FetchMeter, Read, fetch_item, read_permissions
from brain.core.job_types import read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_calc import needs_ingest, unconfirmed
from brain.core.reconcile_unit import Unit, Writer


async def held(
    env: Env, w: Writer, before: dict[str, AssetState], item: DiscoveredItem
) -> Unit | None:
    """The unit of an item a retired collection holds or hides, which is not read; else None."""
    ext = item.ref.external_id
    async with env.connect() as conn:
        hold = await retired_reads.hold_of(conn, w.source_id, ext, item.collection_id, lock=False)
    return None if hold is None else Unit(ext, before.get(ext), item, held=True)


async def not_reached(
    env: Env,
    w: Writer,
    totals: Counts,
    before: dict[str, AssetState],
    items: Sequence[DiscoveredItem],
    name: str,
) -> list[Unit]:
    """What ``held`` gives for each of ``items``, asked once for all; the others are not written,
    and counted ``name``."""
    named = [(item.ref.external_id, item.collection_id) for item in items]
    async with env.connect() as conn:
        holds = await retired_reads.holds_of(conn, w.source_id, named)
    units = [
        Unit(item.ref.external_id, before.get(item.ref.external_id), item, held=True)
        for item, hold in zip(items, holds, strict=True)
        if hold is not None
    ]
    if len(units) < len(items):
        totals.add(name, len(items) - len(units))
    return units


async def read_unit(
    env: Env,
    connector: BoundConnector,
    source: Source,
    before: dict[str, AssetState],
    item: DiscoveredItem,
    meter: FetchMeter,
) -> Unit:
    ext = item.ref.external_id
    old = before.get(ext)
    ingest, recheck = needs_ingest(old, item), unconfirmed(old, item)
    fetch = None
    if recheck or (ingest and item.status == "available"):
        fetch = await fetch_item(connector, source, item.ref, env.store, meter)
        if fetch.status == GONE:  # treated like a missing item (no read, no evidence)
            return Unit(ext, old, item, fetch, delete=True)
    read = await read_permissions(connector, source, item.ref, env.clock)
    return Unit(ext, old, item, fetch, read, ingest, recheck)


def refused_unit(env: Env, before: dict[str, AssetState], entry: RefusedItem) -> Unit:
    """A listed item the guard refused: listed (never a missing-item deletion), neither fetched nor
    read; its read is ``error``, so an older grant never stays current."""
    assert entry.external_id is not None
    ext = entry.external_id
    return Unit(ext, before.get(ext), read=Read(ERROR, read_clock(env.clock)), refused=entry)
