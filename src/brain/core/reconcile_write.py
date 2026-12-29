"""One item's writes in a reconcile write transaction (M02-11 10 b to f; the case table g).
 ``write_unit`` runs in a transaction that already holds the source's ``sync_checkpoints`` lock.
It re-reads the item's asset by ``(source_id, external_id)`` with ``FOR NO KEY UPDATE`` (never by
the snapshot's id) and compares it with the snapshot (``snapshot.changed``). The snapshot holds no
deleted item: one that was deleted then and has not changed since (``snapshot.deleted_before``) is
unchanged, and its locked state takes the place of the missing one. Each item is written at most
once per attempt, in its own savepoint, so reconcile never compares an item against its own
earlier write.

* **A read counts for a content only if the source still gave it after the read**
  (``docs/work/M12-100.md``; asked before the transaction, ``brain.core.reconcile_confirm``). The
  write is held back where it would bring new content without a yes, or, without content, move a
  held text (``brain.core.content_writes``): the collection and coverage ``stale`` are written and
  of the read what it takes away. What is recorded for the content the asset holds after the write
  is decided there too. A unit whose question a limit left open (``Unit.waiting``) gets only what
  its read takes away. An item fetched over a ``skipped`` revision that is still too large gets
  coverage ``skipped``.
* Changed since the snapshot: no change, revision, content reference or coverage row; counted
  ``skipped_concurrent``. If the asset is live and reconcile read its permissions, what that read
  takes away is still recorded (a revocation is never withheld); it gives nothing. A
  ``CatalogError`` other than ``UnknownAsset`` from that write rolls it back and ``error`` evidence
  is written instead; no failure record.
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
from brain.core.content_writes import hold_back, record_confirmed, renamed_unproven, shown
from brain.core.engine_counts import Counts
from brain.core.engine_reasons import reason_of
from brain.core.item_reads import DENIED, ERROR, KNOWN, Read
from brain.core.item_writes import (
    behind_source,
    record_failure,
    record_outcome,
    record_withdrawal,
    set_collection,
)
from brain.core.job_types import read_clock
from brain.core.principals import in_both
from brain.core.reconcile_calc import CHANGED, FAILED, run_key
from brain.core.reconcile_confirm import confirms, keeps, still_skipped
from brain.core.reconcile_evidence import evidence_only, hidden_since, retired
from brain.core.reconcile_removal import delete, refused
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
                await evidence_only(w, conn, unit.read, current, only_takes_away=True)
    elif unit.delete:
        await delete(w, conn, unit)
    elif unit.refused is not None:
        await refused(w, conn, unit, unit.refused)
    elif unit.not_stored and current is not None:
        await _not_stored(w, conn, unit, current)
    elif unit.waiting:
        await _withdraw(w, conn, unit, current)
    else:
        hidden = await hidden_since(conn, unit.old, current)
        await _write(w, conn, unit, current, placed=placed, hidden=hidden)


async def _withdraw(
    w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, current: AssetState | None
) -> None:
    """A unit whose question a limit left open: what its read takes away, and nothing else. A
    read that takes nothing away is not recorded, so the item counts as not read for this job and
    the next attempt asks for it among the first."""
    if unit.read is None or current is None or not current.live:
        return
    held = await evidence.known_principals(conn, current.id)
    nothing_lost = held is not None and in_both(held, unit.read.principals) == set(held)
    if nothing_lost and unit.read.status == KNOWN:
        return
    if await hidden_since(conn, unit.old, current):
        w.counts.add("left_hidden")
    else:
        await evidence_only(w, conn, unit.read, current, only_takes_away=True)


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
    w: Writer,
    conn: psycopg.AsyncConnection[Any],
    unit: Unit,
    current: AssetState | None,
    *,
    placed: bool,
    hidden: bool,
) -> None:
    assert unit.item is not None
    assert unit.read is not None
    item, read = Counts(), unit.read
    has_content = unit.fetch is not None and unit.fetch.content is not None
    try:
        async with conn.transaction():
            if unit.denied or (
                (unit.ingest or unit.recheck) and await keeps(w, conn, unit, current, read)
            ):
                if unit.recheck:
                    item.add("unconfirmed")
                    if await _written_before(w, conn, unit):
                        read = Read(ERROR, read.now)
                elif unit.fetch is not None and unit.fetch.status == DENIED:
                    item.add(DENIED)
                named = unit.item.collection_id
                moved = current is None or named != current.collection
                collection = w.collections.get(named or "") if moved else None
                recorded = None if hidden else read
                now = read_clock(w.env.clock)
                await hold_back(conn, current, collection, recorded, now, item)
                if hidden:
                    item.add("left_hidden")
            else:
                was = None if read.at_one_moment else await shown(conn, w.source_id, unit.external_id)
                if unit.recheck and not await confirms(w, conn, unit):
                    item.add("unconfirmed")
                    await still_skipped(w, conn, unit, current)
                    if await _written_before(w, conn, unit):
                        read = Read(ERROR, read.now)
                elif (unit.ingest or unit.recheck) and not await _apply(w, conn, unit, item):
                    read = Read(ERROR, read.now)
                after = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
                if hidden:
                    item.add("left_hidden")
                elif (
                    after is None
                    or not after.live
                    or await renamed_unproven(conn, w.source_id, after, was, read, item)
                ):
                    pass
                elif placed and not has_content and unit.confirmed is None:
                    await record_withdrawal(conn, after.id, read, item)
                else:
                    await record_confirmed(conn, current, after, unit.confirmed, read, item)
    except UnknownAsset:
        w.counts.add("skipped_concurrent")
        return
    except CatalogError as error:
        await _failed(w, conn, unit, reason_of(error))
        return
    w.counts.merge(item)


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
