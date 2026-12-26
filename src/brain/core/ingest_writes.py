"""What a sync writes for one entry of a batch without its content: a deletion,
what a retired collection holds back, and an item hidden until the retry of a batch that left out an
entry of it; and what the read of its permissions takes away from an item whose new content was not
stored (``brain.core.ingest_item`` decides which entry gets what).

Every function runs in the batch transaction, under the source's checkpoint lock.
``Context.identified`` names the item whose write is running: if it raises, the batch rolls back
and the engine hides that item (M02-8 9).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import assets, evidence, known, retired_reads, snapshot
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import Change, CheckedConnector, RateLimited, Source
from brain.core.content_store import ContentStore
from brain.core.engine_counts import Counts
from brain.core.item_reads import FetchMeter, ItemCalls, read_permissions
from brain.core.item_writes import record_outcome, record_withdrawal
from brain.core.job_types import Clock, read_clock
from brain.core.store_refusals import NOT_STORED, Refusals


@dataclass
class Context:
    source_id: UUID
    connector: CheckedConnector
    source: Source
    store: ContentStore
    clock: Clock
    counts: Counts
    identified: str | None = None
    limit: RateLimited | None = None  # what ended the reads of this batch
    refusals: Refusals = field(default_factory=Refusals)  # the first ends the run with its batch
    left_out: set[str] = field(default_factory=set)  # items with an entry left out for either
    applied: set[str] = field(default_factory=set)  # items with an entry applied in this batch
    meter: FetchMeter = field(default_factory=FetchMeter)  # of the attempt, over its batches

    @property
    def failure(self) -> Exception | None:
        """What ends the run after this batch: the limit, whose wait says when a retry can work,
        before the store's error."""
        return self.limit or self.refusals.error

    def next_batch(self) -> None:
        self.counts = Counts()
        self.applied.clear()

    def leave_out(self, external_id: str) -> None:
        self.left_out.add(external_id)
        self.counts.add("left_out")


async def retired(
    ctx: Context, conn: psycopg.AsyncConnection[Any], external_id: str, named: str | None
) -> bool:
    """Whether the item is left alone because a collection is retired: held, or hidden with
    ``error`` evidence (M12-13 decisions 1 and 2). The collection rows stay locked until the batch
    commits."""
    hold = await retired_reads.hold_of(conn, ctx.source_id, external_id, named, lock=True)
    if hold is None:
        return False
    if hold == retired_reads.HIDDEN:
        ctx.identified = external_id
        state = await snapshot.lock_asset(conn, ctx.source_id, external_id)
        assert state is not None  # live under the checkpoint lock
        await evidence.record_unreadable(conn, state.id, "error", read_clock(ctx.clock))
        ctx.identified = None
    ctx.counts.add("retired")
    return True


async def hide(ctx: Context, conn: psycopg.AsyncConnection[Any], external_id: str) -> None:
    """The entry comes after one of the same item that was left out: applied now, it would be out of
    order. ``error`` evidence on the stored item if it is live, with no key, so the item is
    invisible at once (D13) and the retry still applies its entries in their order."""
    await _hide_live(ctx, conn, external_id)
    ctx.leave_out(external_id)


async def _hide_live(ctx: Context, conn: psycopg.AsyncConnection[Any], external_id: str) -> None:
    ctx.identified = external_id
    state = await snapshot.lock_asset(conn, ctx.source_id, external_id)
    if state is not None and state.live:
        await evidence.record_unreadable(conn, state.id, "error", read_clock(ctx.clock))
    ctx.identified = None


async def not_stored(
    ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change, connector: ItemCalls
) -> None:
    """The content of the entry was not stored (``docs/work/M12-95.md`` decisions 2, 3 and 6):
    nothing of it is written, and what the item's permissions take away now is. They are read only
    while its evidence is ``known``: else there is nothing to take away. The read is younger than
    every entry of the batch, so the item's later entries need none.

    An item with an entry applied earlier in this batch is hidden unread, whatever its permissions
    say (the amendment's point 8): that entry can have put the rights of now on a text of before,
    or an older text under rights that were there already."""
    ctx.counts.add(NOT_STORED)
    ctx.left_out.add(change.external_id)
    if change.external_id in ctx.applied:
        await _hide_live(ctx, conn, change.external_id)
        return
    asset_id = await evidence.known_asset(conn, ctx.source_id, change.external_id)
    if asset_id is None:
        return
    read = await read_permissions(connector, ctx.source, change.ref, ctx.clock)
    ctx.identified = change.external_id
    item = Counts()
    try:
        async with conn.transaction():
            await record_withdrawal(conn, asset_id, read, item)
    except CatalogError:
        async with conn.transaction():
            await evidence.record_unreadable(conn, asset_id, "error", read_clock(ctx.clock))
    else:
        ctx.counts.merge(item)
    ctx.identified = None


async def gone_key(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> str:
    """The key of the deletion of an item ``fetch`` just found gone (``docs/work/M12-16.md`` 2).

    ``gone:<change_key>``; but when that is logged and the asset is live, it was restored since and
    this is a new deletion: ``gone-again:`` and a digest of the change key and the asset's last
    logged key. Each restore logs a key, so each cycle derives a new one, from the event and the
    catalog alone. The caller holds the checkpoint lock.
    """
    key = f"gone:{change.change_key}"
    if not await snapshot.key_logged(conn, ctx.source_id, change.external_id, key):
        return key
    held = (await known.lookup(conn, ctx.source_id, [change.external_id]))[change.external_id]
    if held.deleted:
        return key  # a replay: ``apply_change`` finds the key and changes nothing
    text = json.dumps(
        [change.change_key, held.change_key], ensure_ascii=True, separators=(",", ":")
    )
    return "gone-again:" + hashlib.sha256(text.encode("ascii")).hexdigest()


async def delete(
    ctx: Context, conn: psycopg.AsyncConnection[Any], external_id: str, path: str | None, key: str
) -> None:
    ctx.identified = external_id
    async with conn.transaction():
        applied = await assets.apply_change(
            conn, assets.Change(ctx.source_id, external_id, "deleted", key, path=path)
        )
        if applied.applied and applied.asset_id is not None:  # not a replayed key (D8)
            await record_outcome(
                conn, applied.asset_id, "deleted", "gone", None, read_clock(ctx.clock)
            )
    ctx.identified = None
    ctx.counts.add(applied.kind if applied.kind is not None else "replayed")
