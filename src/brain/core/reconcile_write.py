"""One item's writes in a reconcile write transaction (M02-11 10 b to f; the case table g).
 ``write_unit`` runs in a transaction that already holds the source's ``sync_checkpoints`` lock.
It re-reads the item's asset by ``(source_id, external_id)`` with ``FOR NO KEY UPDATE`` (never by
the snapshot's id) and compares it with the snapshot (``snapshot.changed``). The snapshot holds no
deleted item: one that was deleted then and has not changed since (``snapshot.deleted_before``) is
unchanged, and its locked state takes the place of the missing one. Each item is written at most
once per attempt, in its own savepoint, so reconcile never compares an item against its own
earlier write.

* Changed since the snapshot: no change, revision, content reference or coverage row; counted
  ``skipped_concurrent``. If the asset is live and reconcile read its permissions, that read is
  still recorded (a revocation is never withheld). A ``CatalogError`` other than ``UnknownAsset``
  from that write rolls it back and ``error`` evidence is written instead; no failure record.
* Unchanged but **placed** (``snapshot.placed``: a sync wrote its collection alone, M12-96 amendment
  3): written like any unchanged item, but in the collection it has now, not the listed one. If no
  content came with it, only what its read takes away counts: the source may have a newer text.
* **Hidden since the snapshot** (``docs/work/M05-21.md`` decision 1): the asset is live and its
  current evidence is ``error`` and another row than in the snapshot. Someone else found it not to
  be shown after reconcile's listing was read, so reconcile's own read is not recorded, on a changed
  or an unchanged item, and the item is counted ``left_hidden``. Every other write is as below.
* Unchanged: the missing-item or ``ItemGone`` deletion, or the repair / re-ingest / evidence
  refresh. After the (possibly replayed) write, the evidence of the read is recorded on the asset
  if it is live at that point, so a restored or created asset never stays under older evidence and
  a replay never skips it. It is not recorded for a deleted asset, for an item that went through
  the failure record (whose ``error`` evidence is then the item's evidence), or when reconcile
  made no read.
* A write whose key is a **replay** (an earlier attempt of the run wrote the item, perhaps hours
  ago) changes nothing in the catalog, so the read is recorded only if the item already is what the
  write would have made it (``catalog.replays``); otherwise ``error`` evidence takes its place, and
  the next reconcile, whose keys are new, repairs the item. New principals never get to see the
  content, path, title, link or collection they were not given (``docs/work/M12-20.md`` 5).
* An item fetched only because its coverage is ``stale`` or ``failed``, its current revision
  ``denied`` or its stored content lost (``Unit.recheck``, ``docs/work/M12-22.md``, ``M12-26.md``,
  ``M12-93.md``) is written, under the same key and rules, only when the fetch brought content that
  is not behind the listing: the listed revision, or one never held. After anything else it is
  **kept**: no change, revision or coverage row, counted ``unconfirmed``, and the read is recorded,
  so its state and the warning ``stale`` stay until a later reconcile confirms it. If the run's
  ``changed`` key is already logged, an earlier attempt wrote the item and nothing confirms what it
  left: ``error`` evidence takes the place of the read.
* An item whose new content was not stored, because the content store refused it or is asked no more
  (``Unit.not_stored``, ``docs/work/M12-95.md`` decisions 2 and 3), keeps what it has: no change,
  revision or path. The collection it is listed in is written alone, with coverage ``stale``
  (``item_writes.set_collection``), so that retiring that one hides the item. Of its read only what
  it takes away is written, on a changed item too, since the older text stands here. One that was
  fetched only for ``Unit.recheck`` is counted ``unconfirmed``; the rule above for a logged key
  holds for it.
* ``UnknownAsset`` is caught before any other ``CatalogError``: the item is counted
  ``skipped_concurrent`` and never goes to the failure record, which would create the asset again.
* A deletion that raises is not sent to a failure record: it propagates, the write transaction
  rolls back and the run fails and retries; the engine then writes ``error`` evidence for the item
  (``Writer.identified``, M02-8 9).
* A listed item the guard refused (``Unit.refused``) goes to the failure record with
  ``contract_violation`` (no fetch, no read; its ``error`` evidence hides the asset). Changed since
  the snapshot, it is counted ``skipped_concurrent`` and gets ``error`` evidence if live.
* A missing-item ``deleted`` replayed on an asset a sync restored in between leaves it live: it
  gets ``error`` evidence and is counted ``replayed_live``.
* A listed item of a retired collection (``retired_reads``, asked under the lock; M12-13) is
  counted ``retired``. Held: of a read made before the retirement what it takes away, ``error``
  evidence for one that the guard refused, else nothing (``reconcile_evidence.retired``). Hidden,
  or held only when ``held`` asked (so it was not read; a reinstate committed since): ``error``
  evidence if live and nothing else. A deletion the source reported is applied all the same (D13).
* Coverage (M02-6): the events of a write go to ``brain.core.coverage`` in the item's savepoint,
  under the lock this transaction already holds, and only when the catalog change was applied (a
  replayed key causes none, so a sync's state is never overwritten by a retry). An item counted
  ``skipped_concurrent`` gets no coverage write of any kind (as it gets no change, revision or
  content reference); a deletion removes the row; a failure record gives ``failed``.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.catalog import assets, evidence, replays, retired_reads, snapshot
from brain.core.catalog.errors import CatalogError, UnknownAsset
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_refusals import RefusedItem
from brain.core.engine_counts import Counts
from brain.core.engine_reasons import CONTRACT_VIOLATION, reason_of
from brain.core.item_reads import ERROR, Read
from brain.core.item_writes import (
    behind_source,
    record_failure,
    record_outcome,
    record_read,
    record_withdrawal,
    set_collection,
)
from brain.core.job_types import read_clock
from brain.core.reconcile_calc import CHANGED, DELETED, FAILED, run_key
from brain.core.reconcile_evidence import evidence_only, hidden_since, retired
from brain.core.reconcile_unit import Unit, Writer, change_of, leave_place

__all__ = ["Unit", "Writer", "write_unit"]


async def write_unit(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    listed = unit.item or unit.refused
    hold = None
    if listed is not None:  # before the asset's lock
        hold = await retired_reads.hold_of(
            conn, w.source_id, unit.external_id, listed.collection_id, lock=True
        )
    current = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
    if unit.old is None and await snapshot.deleted_before(conn, current, w.seen_to):
        unit.old = current
    stale = snapshot.changed(unit.old, current)
    placed = not stale and snapshot.placed(unit.old, current)
    if placed:
        leave_place(unit)
    if (hold is not None or unit.held) and (stale or not unit.delete):
        await retired(w, conn, unit, current, hold)
    elif stale:
        w.counts.add("skipped_concurrent")
        if unit.read is not None and current is not None and current.live:
            if await hidden_since(conn, unit.old, current):
                w.counts.add("left_hidden")
            else:
                await evidence_only(w, conn, unit.read, current, only_takes_away=unit.not_stored)
    elif unit.delete:
        await _delete(w, conn, unit)
    elif unit.refused is not None:
        await _refused(w, conn, unit, unit.refused)
    elif unit.not_stored and current is not None:
        await _not_stored(w, conn, unit, current)
    else:
        hidden = await hidden_since(conn, unit.old, current)
        await _write(w, conn, unit, placed=placed, hidden=hidden)


async def _delete(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    if unit.old is None or not unit.old.live:
        return  # a tombstone, a deleted asset or none at all: no new ``deleted`` (M01-9 3)
    w.identified = unit.external_id
    async with conn.transaction():
        applied = await assets.apply_change(
            conn,
            assets.Change(w.source_id, unit.external_id, "deleted", run_key(w.run_id, DELETED)),
        )
        if applied.applied and applied.asset_id is not None:
            await record_outcome(
                conn, applied.asset_id, "deleted", "gone", None, read_clock(w.env.clock)
            )
            w.counts.add("deleted")
        else:
            after = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
            if after is not None and after.live:
                await evidence.record_unreadable(conn, after.id, "error", read_clock(w.env.clock))
                w.counts.add("replayed_live")
    w.identified = None


async def _refused(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, entry: RefusedItem
) -> None:
    """The failure record of a listed item the guard refused: its path if that passed, else the
    stored asset's; no stored asset and no path: no asset, counted ``refused``."""
    path = entry.path or (unit.old.path if unit.old is not None else None)
    if path is None:
        w.counts.add("refused")
        return
    w.identified = unit.external_id
    await record_failure(
        conn,
        w.source_id,
        unit.external_id,
        run_key(w.run_id, FAILED),
        path=path,
        reason=CONTRACT_VIOLATION,
        collection_external_id=entry.collection_id,
        title=None,
        source_revision=entry.source_revision,
        now=read_clock(w.env.clock),
    )
    w.identified = None
    w.counts.add("failed")


async def _not_stored(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, current: AssetState
) -> None:
    assert unit.item is not None
    named = unit.item.collection_id
    collection = w.collections.get(named or "")
    if collection is not None and current.live and named != current.collection:
        await set_collection(conn, current.id, collection, read_clock(w.env.clock))
    if unit.recheck:
        w.counts.add("unconfirmed")
    if await hidden_since(conn, unit.old, current):
        w.counts.add("left_hidden")
    elif unit.recheck and await _written_before(w, conn, unit):
        w.identified = unit.external_id
        await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
        w.identified = None
    elif unit.read is not None:
        await evidence_only(w, conn, unit.read, current, only_takes_away=True)


async def _written_before(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> bool:
    """Whether an earlier attempt of the run wrote the item, which nothing confirms now."""
    key = run_key(w.run_id, CHANGED)
    return await snapshot.key_logged(conn, w.source_id, unit.external_id, key)


async def _write(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, *, placed: bool, hidden: bool
) -> None:
    assert unit.item is not None
    assert unit.read is not None
    item, read = Counts(), unit.read
    has_content = unit.fetch is not None and unit.fetch.content is not None
    record = record_withdrawal if placed and not has_content else record_read
    try:
        async with conn.transaction():
            if unit.recheck and not await _confirms(w, conn, unit):
                item.add("unconfirmed")
                if await _written_before(w, conn, unit):
                    read = Read(ERROR, read.now)
            elif (unit.ingest or unit.recheck) and not await _apply(w, conn, unit, item):
                read = Read(ERROR, read.now)
            after = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
            if hidden:
                item.add("left_hidden")
            elif after is not None and after.live:
                await record(conn, after.id, read, item)
    except UnknownAsset:
        w.counts.add("skipped_concurrent")
        return
    except CatalogError as error:
        await _failed(w, conn, unit, reason_of(error))
        return
    w.counts.merge(item)


async def _confirms(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> bool:
    """Whether the new fetch of an unconfirmed item brought content that is not behind the
    listing. Asked under the lock."""
    item, fetch = unit.item, unit.fetch
    assert item is not None
    return (
        fetch is not None
        and fetch.content is not None
        and not await behind_source(
            conn, w.source_id, unit.external_id, item.source_revision, fetch
        )
    )


async def _apply(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, counts: Counts) -> bool:
    """Write the item; whether the asset now is what the write makes it (no: a replayed key left it
    as an earlier attempt wrote it, and the source has changed since)."""
    item, fetch = unit.item, unit.fetch
    assert item is not None
    change = change_of(w, unit)
    behind = await behind_source(conn, w.source_id, unit.external_id, item.source_revision, fetch)
    applied = await assets.apply_change(conn, change)
    counts.add(applied.kind if applied.applied and applied.kind else "replayed")
    if fetch is not None:
        counts.add(fetch.status)
    if applied.applied and applied.asset_id is not None and applied.kind is not None:
        # a replayed key changed no catalog row, so it changes no coverage
        status, reason = (fetch.status, fetch.reason) if fetch else ("skipped", item.reason)
        await record_outcome(
            conn,
            applied.asset_id,
            applied.kind,
            status,
            reason,
            read_clock(w.env.clock),
            behind=behind,
        )
    return applied.applied or await replays.holds(conn, change)


async def _failed(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, reason: str) -> None:
    item = unit.item
    assert item is not None
    content = unit.fetch.content if unit.fetch is not None else None
    revision = None
    if unit.ingest:
        revision = content.source_revision if content else item.source_revision
    elif unit.recheck:  # the listed revision is the current one: the record never moves it
        revision = item.source_revision
    w.identified = unit.external_id
    await record_failure(
        conn,
        w.source_id,
        unit.external_id,
        run_key(w.run_id, FAILED),
        path=item.path or unit.external_id,
        reason=reason,
        collection_external_id=item.collection_id,
        title=None,
        source_revision=revision,
        now=read_clock(w.env.clock),
    )
    w.identified = None
    w.counts.add("failed")
