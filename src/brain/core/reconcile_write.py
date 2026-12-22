"""One item's writes in a reconcile write transaction (M02-11 10 b to f; the case table g).
 ``write_unit`` runs in a transaction that already holds the source's ``sync_checkpoints`` lock.
It re-reads the item's asset by ``(source_id, external_id)`` with ``FOR UPDATE`` (never by the
snapshot's id) and compares it with the snapshot (``snapshot.changed``). Each item is written at
most once per attempt, in its own savepoint, so reconcile never compares an item against its own
earlier write.

* Changed since the snapshot: no change, revision, content reference or coverage row; counted
  ``skipped_concurrent``. If the asset is live and reconcile read its permissions, that read is
  still recorded (a revocation is never withheld). A ``CatalogError`` other than ``UnknownAsset``
  from that write rolls it back and ``error`` evidence is written instead; no failure record.
* Unchanged: the missing-item or ``ItemGone`` deletion, or the repair / re-ingest / evidence
  refresh. After the (possibly replayed) write, the evidence of the read is recorded on the asset
  if it is live at that point, so a restored or created asset never stays under older evidence and
  a replay never skips it. It is not recorded for a deleted asset, for an item that went through
  the failure record (whose ``error`` evidence is then the item's evidence), or when reconcile
  made no read.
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
  counted ``retired``. Held: nothing is written. Hidden, or held only when ``_unit`` asked (so it
  was not read; a reinstate committed since): ``error`` evidence if live and nothing else. A
  deletion the source reported is applied all the same (D13).
* Coverage (M02-6): the events of a write go to ``brain.core.coverage`` in the item's savepoint,
  under the lock this transaction already holds, and only when the catalog change was applied (a
  replayed key causes none, so a sync's state is never overwritten by a retry). An item counted
  ``skipped_concurrent`` gets no coverage write of any kind (as it gets no change, revision or
  content reference); a deletion removes the row; a failure record gives ``failed``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import assets, evidence, retired_reads, snapshot
from brain.core.catalog.errors import CatalogError, InvalidInput, UnknownAsset
from brain.core.catalog.revisions import RevisionInput
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.coverage_policy import reason_ok
from brain.core.engine_counts import Counts
from brain.core.engine_env import Env
from brain.core.engine_reasons import CONTRACT_VIOLATION, reason_of
from brain.core.item_reads import Fetch, Read
from brain.core.item_writes import (
    behind_source,
    record_failure,
    record_outcome,
    record_read,
    revision_for,
)
from brain.core.job_types import read_clock
from brain.core.reconcile_calc import DELETED, FAILED, kind_for, run_key


@dataclass
class Unit:
    """One item of a write transaction, with what reconcile read for it before the lock."""

    external_id: str
    old: AssetState | None
    item: DiscoveredItem | None = None
    fetch: Fetch | None = None
    read: Read | None = None
    ingest: bool = False
    delete: bool = False
    refused: RefusedItem | None = None
    held: bool = False  # ``_unit`` neither fetched nor read it: its collection was retired


@dataclass
class Writer:
    env: Env
    source_id: UUID
    run_id: UUID
    job_attempt: int
    collections: dict[str, UUID] = field(default_factory=dict)
    counts: Counts = field(default_factory=Counts)
    identified: str | None = None


async def write_unit(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    listed = unit.item or unit.refused
    hold = None
    if listed is not None:  # before the asset's lock
        hold = await retired_reads.hold_of(
            conn, w.source_id, unit.external_id, listed.collection_id, lock=True
        )
    current = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
    stale = snapshot.changed(unit.old, current)
    if (hold is not None or unit.held) and (stale or not unit.delete):
        await _retired(w, conn, current, hide=hold != retired_reads.HELD)
    elif stale:
        w.counts.add("skipped_concurrent")
        if unit.read is not None and current is not None and current.live:
            await _evidence_only(w, conn, unit.read, current)
    elif unit.delete:
        await _delete(w, conn, unit)
    elif unit.refused is not None:
        await _refused(w, conn, unit, unit.refused)
    else:
        await _write(w, conn, unit)


async def _retired(
    w: Writer, conn: psycopg.AsyncConnection[Any], current: AssetState | None, *, hide: bool
) -> None:
    if hide and current is not None and current.live:
        w.identified = current.external_id
        await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
        w.identified = None
    w.counts.add("retired")


async def _evidence_only(
    w: Writer, conn: psycopg.AsyncConnection[Any], read: Read, current: AssetState
) -> None:
    item = Counts()
    try:
        async with conn.transaction():
            await record_read(conn, current.id, read, item)
    except UnknownAsset:
        return
    except CatalogError:
        w.identified = current.external_id
        async with conn.transaction():
            await evidence.record_unreadable(conn, current.id, "error", read_clock(w.env.clock))
        w.identified = None
        return
    w.counts.merge(item)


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


async def _write(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit) -> None:
    assert unit.item is not None
    assert unit.read is not None
    item = Counts()
    try:
        async with conn.transaction():
            if unit.ingest:
                await _apply(w, conn, unit, item)
            after = await snapshot.lock_asset(conn, w.source_id, unit.external_id)
            if after is not None and after.live:
                await record_read(conn, after.id, unit.read, item)
    except UnknownAsset:
        w.counts.add("skipped_concurrent")
        return
    except CatalogError as error:
        await _failed(w, conn, unit, reason_of(error))
        return
    w.counts.merge(item)


async def _apply(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, counts: Counts) -> None:
    item = unit.item
    assert item is not None
    fetch = unit.fetch
    content = fetch.content if fetch is not None else None
    kind = kind_for(unit.old)
    revision: RevisionInput | None
    if fetch is None:  # a skipped listing: the reason discover gave, under its revision
        if item.source_revision is None and not reason_ok(item.reason):
            # the same rule RevisionInput applies, so a listing without a revision fails as one
            # with it does (per item) and never reaches the coverage rules as a whole-batch error
            raise InvalidInput("a skipped listing needs a reason code")
        revision = (
            None
            if item.source_revision is None
            else RevisionInput(item.source_revision, "skipped", reason=item.reason)
        )
    else:
        revision = revision_for(fetch, item.source_revision)
    behind = await behind_source(conn, w.source_id, unit.external_id, item.source_revision, fetch)
    applied = await assets.apply_change(
        conn,
        assets.Change(
            w.source_id,
            unit.external_id,
            kind,
            run_key(w.run_id, kind),
            path=content.path if content else item.path,
            title=content.title or None if content else None,
            canonical_url=content.canonical_url if content else None,
            collection_id=w.collections.get(item.collection_id or ""),
            revision=revision,
        ),
    )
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


async def _failed(w: Writer, conn: psycopg.AsyncConnection[Any], unit: Unit, reason: str) -> None:
    item = unit.item
    assert item is not None
    content = unit.fetch.content if unit.fetch is not None else None
    revision = (
        (content.source_revision if content else item.source_revision) if unit.ingest else None
    )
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
