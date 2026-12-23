"""One change of a sync batch, in the batch transaction (criteria 4 to 6; M01-9 8; M02-8 7).

``handle`` is called with the batch connection, inside the batch transaction, after the source's
checkpoint row is locked. What happens to a change:

* a key already logged on the asset is a replay: nothing is read or written (D8), counted
  ``replayed``;
* ``deleted`` is applied (an observed deletion is never skipped, D13); so is ``ItemGone`` from
  ``fetch``, under a key derived from the event (see ``_gone_key``): a replay is a no-op, but an
  item found gone again after a restore is deleted again (M12-16);
* any other kind: ``fetch`` (stored with ``put``), then ``permissions()`` whatever ``fetch`` did
  (a revocation is never missed because the content could not be read), then in the item's savepoint
  the collection, ``apply_change`` with the revision and the evidence of that read (also for an
  ``ignored`` change and for a restore);
* a ``CatalogError`` from that savepoint rolls it back (a restore with it) and the failure record
  of M01-9 8a runs in a new savepoint: a ``failed`` log row, a ``failed`` revision when the change
  carries a source revision, and ``error`` evidence (none on a deleted asset).

Coverage (M02-6): the item's coverage events are written in the same savepoint as the catalog
change that causes them, only when the change was applied: a replayed key (also that of an
``ItemGone`` already applied) and an ``ignored`` change cause no transition; a deletion removes the
row; the failure record gives ``failed`` with its reason code.
The batch transaction, which holds the source's checkpoint lock, commits them with the checkpoint.

``ctx.identified`` names the item whose deletion or failure record is running: if either raises, the
batch rolls back with its checkpoint and the engine writes ``error`` evidence for that item after
the rollback (M02-8 9). Nothing else is caught here: a store error, a database error and
cancellation all roll the batch back.

A change the guard refused (its text failed the one predicate) goes to ``handle_refused``: a
refused ``deleted`` is still applied and any other refused kind goes to the failure record, under
the change's key or the core's ``refused:`` replacement key, so no refused change leaves an older
grant current; a refused ``external_id`` writes nothing.

An item of a retired collection (``brain.core.catalog.retired_reads``, M12-13) is neither fetched,
read nor written, refused or not, and is counted ``retired``; only its deletion is applied. A live
item of another collection that the source now names under a retired one gets ``error`` evidence
and nothing else, so no older grant stays current.

Reason codes are class names or fixed codes, never exception text.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import assets, evidence, known, retired_reads, snapshot
from brain.core.catalog.errors import CatalogError
from brain.core.connector_api import Change, CheckedConnector, Source
from brain.core.connector_refusals import RefusedChange
from brain.core.content_store import ContentStore
from brain.core.engine_counts import Counts
from brain.core.engine_reasons import CONTRACT_VIOLATION, reason_of
from brain.core.item_reads import GONE, Fetch, Read, fetch_item, read_permissions
from brain.core.item_writes import (
    behind_source,
    collection_of,
    record_failure,
    record_outcome,
    record_read,
    revision_for,
)
from brain.core.job_types import Clock, read_clock
from brain.core.known_binding import BoundConnector, in_batch


@dataclass
class Context:
    source_id: UUID
    connector: CheckedConnector
    source: Source
    store: ContentStore
    clock: Clock
    counts: Counts
    identified: str | None = None


async def handle(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> None:
    if await snapshot.key_logged(conn, ctx.source_id, change.external_id, change.change_key):
        ctx.counts.add("replayed")
        return
    if change.kind == "deleted":
        await _delete(ctx, conn, change.external_id, change.path, change.change_key)
        return
    if await _retired(ctx, conn, change.external_id, change.collection_id):
        return
    connector = BoundConnector(ctx.connector, in_batch(conn))
    fetch = await fetch_item(connector, ctx.source, change.ref, ctx.store)
    if fetch.status == GONE:
        ctx.counts.add("gone")
        ctx.identified = change.external_id  # before the key is read: a failure there hides it too
        key = await _gone_key(ctx, conn, change)
        await _delete(ctx, conn, change.external_id, change.path, key)
        return
    read = await read_permissions(connector, ctx.source, change.ref, ctx.clock)
    item = Counts()  # merged only when the item's savepoint committed
    try:
        async with conn.transaction():
            await _apply(ctx, conn, change, fetch, read, item)
    except CatalogError as error:
        await _fail(ctx, conn, change, reason_of(error))
    else:
        ctx.counts.merge(item)


async def handle_refused(
    ctx: Context, conn: psycopg.AsyncConnection[Any], entry: RefusedChange
) -> None:
    """A change the guard refused (``docs/work/M02-15.md`` criterion 4 a and b).

    Its ``external_id`` refused: nothing is written, counted ``refused``. Otherwise, under its own
    key or the core's replacement key (a replayed key is a no-op): a ``deleted`` is applied as a
    deletion (D13), without the fields that were refused; any other kind is neither fetched nor
    read and goes to the failure record with ``contract_violation``, no title, the change's path
    if it passed or else the stored asset's (no stored asset: no asset, counted ``refused``), and
    its collection only if its id passed. The record's ``error`` evidence hides a stored asset.
    An item of a retired collection gets no failure record (see ``_retired``).
    """
    external_id, key = entry.external_id, entry.key
    if external_id is None or key is None:
        ctx.counts.add("refused")
        return
    if await snapshot.key_logged(conn, ctx.source_id, external_id, key):
        ctx.counts.add("replayed")
        return
    if entry.kind == "deleted":
        await _delete(ctx, conn, external_id, entry.path, key)
        return
    if await _retired(ctx, conn, external_id, entry.collection_id):
        return
    path = entry.path
    if path is None:
        stored = await assets.get(conn, ctx.source_id, external_id)
        path = None if stored is None else stored.path
    if path is None:
        ctx.counts.add("refused")
        return
    ctx.identified = external_id
    await record_failure(
        conn,
        ctx.source_id,
        external_id,
        key,
        path=path,
        reason=CONTRACT_VIOLATION,
        collection_external_id=entry.collection_id,
        title=None,
        source_revision=entry.source_revision,
        now=read_clock(ctx.clock),
    )
    ctx.identified = None
    ctx.counts.add("failed")


async def _retired(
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


async def _gone_key(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> str:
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


async def _delete(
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


async def _apply(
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
            title=(content.title if content else None) or change.title,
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


async def _fail(
    ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change, reason: str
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
        title=change.title,
        source_revision=change.source_revision,
        now=read_clock(ctx.clock),
    )
    ctx.identified = None
    ctx.counts.add("failed")
