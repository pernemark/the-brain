"""The write of one change that was read, in the item's savepoint, and the failure record when the
catalog refuses it (``brain.core.ingest_item`` decides which entry gets what, and says why)."""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import Change
from brain.core.engine_counts import Counts
from brain.core.ingest_writes import Context
from brain.core.item_reads import Fetch, Read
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


async def apply(
    ctx: Context,
    conn: psycopg.AsyncConnection[Any],
    change: Change,
    fetch: Fetch,
    read: Read,
    counts: Counts,
) -> None:
    content = fetch.content
    behind = await behind_source(
        conn, ctx.source_id, change.external_id, change.source_revision, fetch
    )
    applied = await assets.apply_change(
        conn,
        assets.Change(
            ctx.source_id,
            change.external_id,
            change.kind,
            change.change_key,
            path=content.path if content else change.path,
            title=title_of(content, change.title),
            canonical_url=content.canonical_url if content else None,
            collection_id=await collection_of(conn, ctx.source_id, change.collection_id),
            revision=revision_for(fetch, change.source_revision),
        ),
    )
    if applied.kind is None or applied.asset_id is None:
        raise CatalogError("the change was not applied")
    if not applied.applied and applied.kind != "ignored":
        counts.add("replayed")  # another run logged this key since the check in handle
        return
    counts.add(fetch.status)
    counts.add(applied.kind)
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
