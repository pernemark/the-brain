"""One change of a sync batch, in the batch transaction (criteria 4 to 6; M01-9 8; M02-8 7).

``handle`` is called with the batch connection, inside the batch transaction, after the source's
checkpoint row is locked. What happens to a change:

* a key already logged on the asset is a replay: nothing is read or written (D8), counted
  ``replayed``;
* ``deleted`` is applied (an observed deletion is never skipped, D13); so is ``ItemGone`` from
  ``fetch``, under a key derived from the event (see ``ingest_writes.gone_key``): a replay is a
  no-op, but an item found gone again after a restore is deleted again (M12-16);
* any other kind: ``fetch`` (stored with ``put``), then ``permissions()`` whatever ``fetch`` did
  (a revocation is never missed because the content could not be read), but after an ``ItemDenied``,
  which gives ``error`` evidence whatever they say; then, for content that was fetched and a
  ``known`` read, the question whether the source still gives it (``brain.core.content_confirm``,
  ``docs/work/M12-100.md``); then in the item's savepoint (``brain.core.ingest_apply``) the
  collection, ``apply_change`` with the revision and the evidence of that read (also for an
  ``ignored`` change and for a restore);
* a permission read that does not say ``at_one_moment`` is made again before the question
  (``docs/work/M12-104.md``), also one of content that was not to be had; with ``permissions_of``
  and ``still_gives`` the first read of the waiting entries is one call too, after every ``fetch``;
* an entry whose question is open **waits** (:func:`flush`): as many as ``ctx.group`` says
  (``brain.core.group_size_calc``) are asked for at once, a connector without the call is asked at
  once, and they are asked before a second entry of one of them and at the end of the batch. At a
  rate limit, at the question or before it, nothing of a waiting entry is written but what its
  read takes away, and it is left out;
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
the rollback (M02-8 9). Nothing else is caught here: a database error and cancellation roll the
batch back.

A change the guard refused (its text failed the one predicate) goes to ``handle_refused``: a
refused ``deleted`` is still applied and any other refused kind goes to the failure record, under
the change's key or the core's ``refused:`` replacement key, so no refused change leaves an older
grant current; a refused ``external_id`` writes nothing.

An item of a retired collection (``brain.core.catalog.retired_reads``, M12-13) is neither fetched
nor read, refused or not, and is counted ``retired``; its deletion is applied. A live one gets
``error`` evidence and nothing else, once in a retirement (M12-96), and so does a live item of
another collection that the source now names under a retired one: no older grant stays current.

A rate limit in ``fetch`` or ``permissions()`` (``docs/work/M12-20.md`` decisions 3 and 4) is kept
in ``ctx.limit``: the batch reads no more, and of the item that met it only the collection is
written (``ingest_writes.place``, as for every entry that is left out, ``docs/work/M12-113.md``).
From there on a change that needs a read is left out, and every other entry gets what it gets above
(a replay, a deletion, a failure record, a retired collection's hold), except that a deletion or a
refused change of an item with an entry left out before it only hides the item
(``ingest_writes.hide``). ``brain.core.ingest`` commits the batch without its checkpoint.

An entry whose content the store refused, or that is not fetched any more because of the refusals
(``brain.core.store_refusals``, ``docs/work/M12-95.md``), is left out too, but the item's
permissions are read, for what they take away, or the item is hidden if an entry of it was applied
before in the batch (``ingest_writes.not_stored``). The reads go on. The later entries of the same
item are treated as behind any entry that was left out.

Reason codes are class names or fixed codes, never exception text.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets, snapshot
from brain.core.connector_api import Change, RateLimited
from brain.core.connector_refusals import RefusedChange
from brain.core.content_confirm import DENIED as DENIED_ANSWER
from brain.core.content_confirm import GONE as GONE_ANSWER
from brain.core.content_confirm import Asker, Claim, fetched_claim, resolve
from brain.core.engine_reasons import CONTRACT_VIOLATION
from brain.core.ingest_apply import write
from brain.core.ingest_writes import (
    Context,
    Waiting,
    delete,
    gone_key,
    hide,
    not_stored,
    place,
    retired,
    withdraw,
)
from brain.core.item_reads import (
    DENIED,
    ERROR,
    GONE,
    KNOWN,
    Fetch,
    Read,
    read_many,
    read_permissions,
)
from brain.core.item_writes import record_failure
from brain.core.job_types import read_clock
from brain.core.known_binding import BoundConnector, in_batch


async def handle(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> None:
    await _in_order(ctx, conn, change.external_id)
    if await snapshot.key_logged(conn, ctx.source_id, change.external_id, change.change_key):
        ctx.counts.add("replayed")
        return
    if change.kind == "deleted":
        if change.external_id in ctx.left_out:
            await hide(ctx, conn, change.external_id)
            return
        await delete(ctx, conn, change.external_id, change.path, change.change_key)
        return
    if await retired(ctx, conn, change.external_id, change.collection_id):
        return
    if ctx.limit is not None or change.external_id in ctx.left_out:
        await _leave_out(ctx, conn, change)
        return
    try:
        await _read_and_apply(ctx, conn, change)
    except RateLimited as error:  # only a read raises it
        ctx.limit = error
        await _leave_out(ctx, conn, change)


async def _leave_out(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> None:
    """An entry that is not applied: of it only the collection is written. The caller has asked
    ``retired``, so a held item is not shown by it."""
    limited = ctx.limit is not None
    await place(ctx, conn, change.external_id, change.collection_id, limited=limited)
    ctx.leave_out(change.external_id)


async def _read_and_apply(ctx: Context, conn: psycopg.AsyncConnection[Any], change: Change) -> None:
    connector = BoundConnector(ctx.connector, in_batch(conn))
    fetch = await ctx.refusals.fetch(connector, ctx.source, change.ref, ctx.store, ctx.meter)
    if fetch is None:
        await not_stored(ctx, conn, change, connector=connector)
        return
    if fetch.status == GONE:
        ctx.counts.add("gone")
        ctx.identified = change.external_id  # before the key is read: a failure there hides it too
        key = await gone_key(ctx, conn, change)
        await delete(ctx, conn, change.external_id, change.path, key)
        return
    if fetch.status == DENIED:
        await write(ctx, conn, change, fetch, Read(ERROR, read_clock(ctx.clock)))
        return
    together = connector.answers_groups and connector.answers_still_gives
    if together and fetch.content is not None:  # read with the others, in one call
        ctx.waiting.append(Waiting(change, fetch))
    else:
        read = await read_permissions(connector, ctx.source, change.ref, ctx.clock)
        claim = _claim(change, fetch, read)
        if claim is None:
            await write(ctx, conn, change, fetch, read)
            return
        ctx.waiting.append(Waiting(change, fetch, claim))
    if not connector.answers_still_gives or len(ctx.waiting) >= ctx.group.size:
        await flush(ctx, conn)


def _claim(change: Change, fetch: Fetch, read: Read) -> Claim | None:
    """That of the content, or, without one, that of a read which is made again: a change without
    text shows a path and title all the same, whomever the read names."""
    if fetch.content is not None:
        return fetched_claim(change.ref, fetch, read)
    if read.status != KNOWN or read.at_one_moment:
        return None
    return Claim(change.ref, fetch, read, change.ref, None)


async def _in_order(ctx: Context, conn: psycopg.AsyncConnection[Any], external_id: str) -> None:
    """The entries of an item are written in their order, and a call has each item once."""
    if any(entry.change.external_id == external_id for entry in ctx.waiting):
        await flush(ctx, conn)


async def flush(ctx: Context, conn: psycopg.AsyncConnection[Any]) -> None:
    """Read and ask for the waiting entries, unless a rate limit was met, and write each."""
    waiting, ctx.waiting = ctx.waiting, []
    if not waiting:
        return
    connector = BoundConnector(ctx.connector, in_batch(conn))
    unread = [entry for entry in waiting if entry.claim is None]
    if unread and ctx.limit is None:
        refs = tuple(entry.change.ref for entry in unread)
        reads = await read_many(connector, ctx.source, refs, ctx.clock)
        ctx.limit = reads.limit
        for entry in unread:
            read = reads.found.get(entry.change.external_id)
            if read is None:  # not reached
                continue
            entry.claim = fetched_claim(entry.change.ref, entry.fetch, read)
            if entry.claim is None:  # nothing to ask: it is written at once
                await write(ctx, conn, entry.change, entry.fetch, read)
                waiting.remove(entry)
    if ctx.limit is None:
        asker = Asker(connector, ctx.source, ctx.store, ctx.clock, ctx.meter, ctx.refusals)
        claims = [entry.claim for entry in waiting if entry.claim is not None]
        ctx.limit = await resolve(asker, claims)
    for entry in waiting:
        await _answered(ctx, conn, entry)
    if ctx.limit is None:
        ctx.group.written()


async def _answered(ctx: Context, conn: psycopg.AsyncConnection[Any], entry: Waiting) -> None:
    change, claim = entry.change, entry.claim
    ext = change.external_id
    if claim is None:  # the limit came before its permissions were read
        await _leave_out(ctx, conn, change)
        return
    assert claim.fetch is not None  # what a sync waits for was fetched, with content or not
    if claim.not_stored:  # the store refused the second content
        await not_stored(ctx, conn, change, read=claim.read)
    elif claim.answer is None:  # the limit: what the read takes away, and nothing else
        await withdraw(ctx, conn, ext, claim.read)
        await _leave_out(ctx, conn, change)
    elif claim.answer == GONE_ANSWER:
        ctx.counts.add("gone")
        ctx.identified = ext
        key = await gone_key(ctx, conn, change)
        await delete(ctx, conn, ext, change.path, key)
    else:
        denied = claim.answer == DENIED_ANSWER
        await write(ctx, conn, change, claim.fetch, claim.read, claim.confirmed, denied=denied)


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
    An item of a retired collection gets no failure record (see ``retired``), and one with an entry
    left out before this one is only hidden (see ``hide``).
    """
    external_id, key = entry.external_id, entry.key
    if external_id is None or key is None:
        ctx.counts.add("refused")
        return
    await _in_order(ctx, conn, external_id)
    if await snapshot.key_logged(conn, ctx.source_id, external_id, key):
        ctx.counts.add("replayed")
        return
    left_out = external_id in ctx.left_out
    if entry.kind == "deleted" and not left_out:
        await delete(ctx, conn, external_id, entry.path, key)
        return
    if entry.kind != "deleted" and await retired(ctx, conn, external_id, entry.collection_id):
        return
    if left_out:
        if entry.kind != "deleted":
            limited = ctx.limit is not None
            await place(ctx, conn, external_id, entry.collection_id, limited=limited)
        await hide(ctx, conn, external_id)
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
