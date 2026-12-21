"""Writes the sync and the reconcile share: revisions, evidence, the failure path, hiding an item.

* ``revision_for`` builds the revision a fetch outcome records. A denied, skipped or failed
  observation carries the source revision the connector gave (never invented); without one there is
  no revision row (M02-8 12).
* ``record_read`` records one permission read: ``known`` evidence as given (its ``read_at`` may stay
  not current, which is counted), ``unknown`` and ``error`` through ``record_unreadable``, so a
  failed read never leaves an older grant current (D5, M01-9 4).
* ``record_failure`` is the failure record of M01-9 8a followed by ``error`` evidence, in its own
  savepoint. On a deleted asset only the log row is written.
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

from brain.core.catalog import evidence, failures, snapshot, sources
from brain.core.catalog.revisions import RevisionInput
from brain.core.content_ledger import ConnectionProvider
from brain.core.engine_counts import Counts, class_name
from brain.core.item_reads import FETCHED, KNOWN, Fetch, Read
from brain.core.job_types import Clock, read_clock

logger = logging.getLogger(__name__)


def revision_for(fetch: Fetch, source_revision: str | None) -> RevisionInput | None:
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
        )
    if source_revision is None:
        return None
    return RevisionInput(source_revision, fetch.status, reason=fetch.reason)


async def collection_of(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str | None
) -> UUID | None:
    """The catalog's id of the source's collection; the engine never invents one."""
    if external_id is None:
        return None
    return (await sources.upsert_collection(conn, source_id, external_id)).id


async def record_read(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, read: Read, counts: Counts
) -> None:
    if read.status == KNOWN:
        assert read.read_at is not None
        recorded = await evidence.record(conn, asset_id, "known", read.principals, read.read_at)
        if not recorded.is_current:
            counts.add("evidence_not_current")
    else:
        counts.add("evidence_unreadable")
        await evidence.record_unreadable(conn, asset_id, read.status, read.now)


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
    reconcile retry): a read that could not be stored never leaves an older grant current.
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
