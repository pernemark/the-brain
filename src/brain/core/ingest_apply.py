"""The write of one change that was read, in the item's savepoint, and the failure record when the
catalog refuses it (``brain.core.ingest_item`` decides which entry gets what, and says why)."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets, snapshot
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import Change
from brain.core.content_writes import (
    Confirmed,
    hold_back,
    holds_back,
    record_confirmed,
    renamed_unproven,
    shown,
)
from brain.core.engine_counts import Counts
from brain.core.engine_reasons import reason_of
from brain.core.ingest_writes import Context
from brain.core.item_reads import DENIED, ERROR, FETCHED, Fetch, Read
from brain.core.item_writes import (
    behind_source,
    collection_of,
    record_failure,
    record_outcome,
    record_read,
    revision_for,
    title_of,
)
from brain.core.job_types import read_clock


async def write(
    ctx: Context,
    conn: psycopg.AsyncConnection[Any],
    change: Change,
    fetch: Fetch,
    read: Read,
    confirmed: Confirmed = None,
    *,
    denied: bool = False,
) -> None:
    """The item's savepoint. ``confirmed`` is what the read counts for; ``denied`` says that the
    source denied the content when it was asked for again, after the read."""
    item = Counts()  # merged only when the item's savepoint committed
    try:
        async with conn.transaction():
            await _apply(ctx, conn, change, fetch, read, confirmed, denied, item)
    except CatalogError as error:
        await fail(ctx, conn, change, fetch, reason_of(error))
    else:
        ctx.counts.merge(item)


async def _apply(
    ctx: Context,
    conn: psycopg.AsyncConnection[Any],
    change: Change,
    fetch: Fetch,
    read: Read,
    confirmed: Confirmed,
    denied: bool,
    counts: Counts,
) -> None:
    content = fetch.content
    before = await snapshot.lock_asset(conn, ctx.source_id, change.external_id)
    held = denied or await holds_back(
        conn,
        ctx.source_id,
        change.external_id,
        before,
        fetch,
        read,
        change.source_revision,
        change.path,
        confirmed,
    )
    if held:
        if denied:
            read = Read(ERROR, read.now)
        counts.add(DENIED if denied else fetch.status)
        moved = before is None or change.collection_id != before.collection
        named = change.collection_id if moved else None
        collection = await collection_of(conn, ctx.source_id, named)
        await hold_back(conn, before, collection, read, read_clock(ctx.clock), counts)
        return
    # the text stays the current one, and nothing of this entry is its title
    keeps_text = (
        content is None
        and before is not None
        and before.live
        and before.revision_status == FETCHED
        and change.source_revision in (None, before.revision_source)
    )
    behind = await behind_source(
        conn, ctx.source_id, change.external_id, change.source_revision, fetch
    )
    was = await shown(conn, ctx.source_id, change.external_id, read)
    applied = await assets.apply_change(
        conn,
        assets.Change(
            ctx.source_id,
            change.external_id,
            change.kind,
            change.change_key,
            path=content.path if content else change.path,
            title=None if keeps_text else title_of(content, change.title),
            canonical_url=content.canonical_url if content else None,
            collection_id=await collection_of(conn, ctx.source_id, change.collection_id),
            revision=revision_for(
                fetch, change.source_revision, ctx.histories.get(change.collection_id or "")
            ),
        ),
    )
    if applied.kind is None or applied.asset_id is None:
        raise CatalogError("the change was not applied")
    if not applied.applied and applied.kind != "ignored":
        counts.add("replayed")  # another run logged this key since the check in handle
        return
    counts.add(fetch.status)
    counts.add(applied.kind)
    after = await snapshot.lock_asset(conn, ctx.source_id, change.external_id)
    if after is not None and after.live:
        if not await renamed_unproven(conn, ctx.source_id, after, was, read, counts):
            await record_confirmed(conn, before, after, confirmed, read, counts)
    else:
        await record_read(conn, applied.asset_id, read, counts)
    await record_outcome(
        conn,
        applied.asset_id,
        applied.kind,
        fetch.status,
        fetch.reason,
        read_clock(ctx.clock),
        behind=behind,
    )
    ctx.applied.add(change.external_id)


async def fail(
    ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change, fetch: Fetch, reason: str
) -> None:
    assert change.path is not None  # every change that is not a deletion has a path
    ctx.identified = change.external_id
    await record_failure(
        conn,
        ctx.source_id,
        change.external_id,
        change.change_key,
        path=change.path,
        reason=reason,
        collection_external_id=change.collection_id,
        title=title_of(fetch.content, change.title),
        source_revision=change.source_revision,
        now=read_clock(ctx.clock),
    )
    ctx.identified = None
    ctx.counts.add("failed")
