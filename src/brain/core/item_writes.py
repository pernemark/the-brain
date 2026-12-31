"""Writes the sync and the reconcile share: revisions, evidence, the failure path, hiding an item.

* ``revision_for`` builds the revision a fetch outcome records. A denied, skipped or failed
  observation carries the source revision the connector gave (never invented); without one there is
  no revision row (M02-8 12).
* ``title_of`` is the title a change is written with: the fetched one alone when there is content,
  also when it is empty (the item has none), else the one the source reported (M12-23).
* ``record_read`` records one permission read: ``known`` evidence as given, ``unknown`` and
  ``error`` through ``record_unreadable``, so a failed read never leaves an older grant current (D5,
  M01-9 4).
  A ``known`` read dated before the current evidence does not become current, which is counted; if
  it lacks a principal that evidence grants, the item is hidden (``evidence.record_known``, M12-28).
* ``record_withdrawal`` records of a read only what it takes away, for content the read was not
  confirmed for, such as that of an item whose new content the content store did not take
  (``docs/work/M12-95.md`` decision 3, ``docs/work/M12-100.md`` decision 4 a), and says whether it
  was recorded as it was.
* ``set_collection`` writes the collection of such an item alone, and makes its coverage
  ``stale``: the source has something that is not held here (``docs/work/M12-96.md``, amendment 3).
* ``record_failure`` is the failure record of M01-9 8a followed by ``error`` evidence, in its own
  savepoint. On a deleted asset only the log row is written.
* ``record_outcome`` and ``behind_source`` are the coverage side (M02-6): the events of what the
  engine saw of one item go to ``brain.core.coverage`` in the same savepoint as the catalog change
  that causes them, only when that change was applied (a replayed key or an ignored change causes
  no transition).
* ``hide_item`` is the evidence write of M01-9 8e / M02-8 9: after a whole-batch rollback, in its
  own short transaction, ``error`` evidence for the item's asset if it exists. It locks one asset
  row and no ``sync_checkpoints`` row, and never raises (a failure of its own is logged by class).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core import coverage
from brain.core import coverage_policy as policy
from brain.core.catalog import (
    asset_place,
    evidence,
    evidence_withdrawal,
    failures,
    revisions,
    snapshot,
    sources,
)
from brain.core.catalog.revisions import RevisionInput
from brain.core.content_ledger import ConnectionProvider
from brain.core.engine_counts import Counts, class_name
from brain.core.item_reads import FETCHED, KNOWN, Content, Fetch, Read
from brain.core.job_types import Clock, read_clock

HELD_BACK = "held_back"  # items whose read was not recorded as it was

logger = logging.getLogger(__name__)


def revision_for(
    fetch: Fetch, source_revision: str | None, history: str | None = None
) -> RevisionInput | None:
    """``history`` is what this run named for the item's collection (M12-106)."""
    content = fetch.content
    if content is not None:
        return RevisionInput(
            content.source_revision,
            FETCHED,
            content_hash=content.content_hash,
            media_type=content.media_type,
            owner=content.owner,
            canonical_url=content.canonical_url,
            fetched_at=content.fetched_at,
            link_history=history,
        )
    if source_revision is None:
        return None
    return RevisionInput(source_revision, fetch.status, reason=fetch.reason)


def title_of(content: Content | None, reported: str | None) -> str | None:
    """The title in the terms of ``assets.Change``: ``None`` keeps the stored one, an empty text
    removes it. The reported title is older than the fetch, so content never falls back to it."""
    return reported if content is None else content.title


async def behind_source(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    reported: str | None,
    fetch: Fetch | None,
) -> bool:
    """Whether the fetch returned a revision the asset already held while the source reported
    another one (a source that lags its own change feed): the item stays ``stale``, not
    ``indexed``. Read before the change is applied, which records the fetched revision."""
    content = None if fetch is None else fetch.content
    if content is None or not policy.may_lag(reported, content.source_revision):
        return False
    return await revisions.is_fetched(conn, source_id, external_id, content.source_revision)


async def record_outcome(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    kind: str,
    status: str,
    reason: str | None,
    now: datetime,
    *,
    behind: bool = False,
) -> None:
    """The coverage events of one applied change: ``kind`` is the kind the catalog logged and
    ``status`` what the fetch gave (``fetched``, ``denied``, ``skipped`` or ``failed``, with its
    ``reason`` code)."""
    steps = policy.observation_steps(kind, status, reason, behind=behind)
    await coverage.record(conn, asset_id, steps, now)


async def collection_of(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str | None
) -> UUID | None:
    """The catalog's id of the source's collection; the engine never invents one."""
    if external_id is None:
        return None
    return (await sources.upsert_collection(conn, source_id, external_id)).id


NEWER = policy.Step(policy.NEWER_SEEN)  # the coverage of a collection written alone: stale
AS_IT_WAS = policy.Step(policy.DISCOVERED)  # a row keeps its state; only its collection follows


def left_step(coverage_state: str | None, *also: str) -> policy.Step:
    """The coverage of an item moved at a rate limit (``docs/work/M12-113.md``): ``stale``, but a
    ``denied`` or ``failed`` one stays, and so do those of ``also``. A reconcile fetches the two
    whatever the listing says, and another denial or error would not turn ``stale`` back."""
    return AS_IT_WAS if coverage_state in (policy.DENIED, policy.FAILED, *also) else NEWER


async def set_collection(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    collection_id: UUID,
    now: datetime,
    step: policy.Step = NEWER,
) -> None:
    await asset_place.set_collection(conn, asset_id, collection_id)
    await coverage.record(conn, asset_id, (step,), now)


def count_held_back(counts: Counts) -> None:
    """Once for an item: ``counts`` are those of one item."""
    if not counts.get(HELD_BACK):
        counts.add(HELD_BACK)


async def record_read(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, read: Read, counts: Counts
) -> None:
    if read.left_out:
        count_held_back(counts)
    if read.status == KNOWN:
        assert read.read_at is not None
        recorded = await evidence.record_known(
            conn, asset_id, read.principals, read.read_at, read.now
        )
        if not recorded.is_current:
            counts.add("evidence_not_current")
    else:
        counts.add("evidence_unreadable")
        await evidence.record_unreadable(conn, asset_id, read.status, read.now)


async def record_withdrawal(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, read: Read, counts: Counts
) -> bool:
    """``record_read`` where the read can take access away and gives none
    (``evidence_withdrawal.record_withdrawal``). Whether it was recorded as it was."""
    recorded = await evidence_withdrawal.record_withdrawal(
        conn, asset_id, read.status, read.principals, read.read_at, read.now
    )
    if read.left_out:
        count_held_back(counts)
    if recorded is None:
        return False
    if read.status != KNOWN:
        counts.add("evidence_unreadable")
    elif not recorded.is_current:
        counts.add("evidence_not_current")
    return not recorded.narrowed


async def record_failure(
    conn: psycopg.AsyncConnection[Any],
    source_id: UUID,
    external_id: str,
    change_key: str,
    *,
    path: str,
    reason: str,
    collection_external_id: str | None,
    title: str | None,
    source_revision: str | None,
    now: datetime,
) -> None:
    """In a new savepoint: the failure record, then ``error`` evidence (not on a deleted asset).

    The evidence is written on every call, also when the key was already logged (a replay in a
    reconcile retry): a read that could not be stored never leaves an older grant current. The
    coverage state ``failed`` (with the reason code) is written only when the key was logged now:
    it follows the catalog change, in the same savepoint, and not on a deleted asset.
    """
    async with conn.transaction():
        collection_id = await collection_of(conn, source_id, collection_external_id)
        record = await failures.record_failed(
            conn,
            source_id,
            external_id,
            change_key,
            path=path,
            reason=reason,
            collection_id=collection_id,
            title=title,
            source_revision=source_revision,
        )
        if not record.asset_deleted:
            await evidence.record_unreadable(conn, record.asset_id, "error", now)
            if record.logged:  # a replayed key changed no catalog row, so it changes no coverage
                await coverage.record(
                    conn, record.asset_id, [policy.Step(policy.FAILED, reason)], now
                )


async def hide_item(
    connect: ConnectionProvider, clock: Clock, source_id: UUID, external_id: str
) -> None:
    try:
        async with connect() as conn, conn.transaction():
            state = await snapshot.lock_asset(conn, source_id, external_id)
            if state is not None:
                await evidence.record_unreadable(conn, state.id, "error", read_clock(clock))
    except Exception as error:  # nothing more is written; the original failure is re-raised
        logger.warning("item not hidden", extra={"fields": {"error_class": class_name(error)}})
