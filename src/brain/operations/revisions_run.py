"""Counting and removing earlier revisions of one item (``docs/work/M12-111.md`` decision 4), for
the command (``revisions``) and the request runner.

A removal is three steps, each safe to repeat, and the same call finishes one that stopped:

1. One transaction with the locks of the purge: the rows become ``removed``, and what points at
   the revisions goes. The content hashes stay.
2. Per blob of these rows, first: a running job that can have taken a revision before step 1
   makes the removal wait (:data:`WAITED_FOR`; ``docs/work/M12-130.md``), and what such a job
   wrote after step 1 is taken out. Then, for a blob that no revision needs: in one transaction
   its extraction records and what they name, then the source blob, each by
   ``content_purge.purge_blob``, which looks for references under its lock. The general purge is
   never called.
3. The hash of a row is cleared while the row is still ``removed`` with it, and the blob is gone
   or named by something else.

The record of who removed which revisions is logged as soon as step 1 has committed, and again
with the numbers at the end. After step 1 nothing is a refusal: a lock that is not given leaves
the removal unfinished.

Nothing here decides who may see content (ADR 0003).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.config import Settings
from brain.core import content_purge
from brain.core.catalog import purge as catalog
from brain.core.catalog import revision_removal as rows
from brain.core.content_store import ContentStore
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import extract_job, extraction_purge
from brain.operations import purge
from brain.operations import revisions_calc as calc
from brain.relationships import infer_job, inference_store, store_purge
from brain.search import (
    code_index_job,
    code_manifest,
    index_job,
    index_purge,
    reindex_job,
)

Conn = psycopg.AsyncConnection[Any]

UNKNOWN_SOURCE = "unknown_source"
UNKNOWN_ITEM = "unknown_item"
TOO_YOUNG = "too_young"
BUSY = "busy"
INDEX_BEHIND = "index_behind"
_LOCKED = (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected)
# The jobs that can write the text of a revision, or what was made of it, after it was removed:
# no statement of theirs asks under a lock whether it is still there (M12-130 decision 6).
WAITED_FOR = (
    extract_job.JOB_KIND,
    infer_job.JOB_KIND,
    code_index_job.JOB_KIND,
    index_job.JOB_KIND,
    reindex_job.JOB_KIND,
)

logger = logging.getLogger("brain.operations.revisions")


class _Waiting(Exception):
    """A blob that the records name was put too lately to be deleted."""


@dataclass(frozen=True, slots=True)
class Removal:
    """``unfinished``: rows that are removed, whose bytes are still there; ``waits_until``: from
    when they can go, where that is what they wait for; ``waits_for``: the kind of job that has to
    run to its end first. ``held_elsewhere``: fetched revisions, of
    other items or the current one, that hold the same bytes and stay readable."""

    source_id: UUID
    item: str
    removed: Sequence[UUID]
    unfinished: Sequence[UUID]
    held_elsewhere: int
    waits_until: str | None
    waits_for: str | None

    def report(self) -> dict[str, Any]:
        return {
            "source": str(self.source_id),
            "item": self.item,
            "removed": [str(each) for each in self.removed],
            "unfinished": [str(each) for each in self.unfinished],
            "held_elsewhere": self.held_elsewhere,
            "waits_until": self.waits_until,
            "waits_for": self.waits_for,
        }


async def _found(conn: Conn, source: str | UUID, item: str) -> tuple[rows.Source, rows.Item]:
    found = await rows.source_of(conn, source)
    if found is None:
        raise calc.Refused(UNKNOWN_SOURCE)
    held = await rows.item_of(conn, found.id, item)
    if held is None:
        raise calc.Refused(UNKNOWN_ITEM)
    return found, held


async def count(settings: Settings, source: str | UUID, item: str) -> calc.Count:
    """The earlier revisions of the item; changes nothing and takes no lock."""
    async with purge.connections(settings)() as conn, conn.transaction():
        found, held = await _found(conn, source, item)
        all_of = await rows.revisions(conn, held.asset_id)
        earlier = calc.listed(all_of, held.current_revision_id)
        sizes = await rows.sizes(conn, _hashes(earlier))
    return calc.Count(found.id, item, earlier, sizes)


def _hashes(revisions: Sequence[rows.Revision]) -> list[str]:
    return sorted({each.content_hash for each in revisions if each.content_hash is not None})


async def _now(conn: Conn) -> datetime:
    row = await (await conn.execute("SELECT clock_timestamp()")).fetchone()
    assert row is not None  # one value
    moment: datetime = row[0]
    return moment


def _from(put: datetime) -> str:
    return calc.shown(put + content_purge.BLOB_GRACE)


async def _refuse_early(conn: Conn, fetched: Sequence[rows.Revision]) -> None:
    """Of the revisions that would be emptied now: none put within the grace of M12-29, and none
    that a document of the index was made from."""
    hashes = _hashes(fetched)
    put = await rows.newest_put(conn, [*hashes, *await extraction_purge.made_of(conn, hashes)])
    if put is not None and put > content_purge.blob_cutoff(await _now(conn)):
        raise calc.Refused(TOO_YOUNG, _from(put))
    if await index_purge.names_revision(conn, [each.id for each in fetched]):
        raise calc.Refused(INDEX_BEHIND)


async def _empty(
    conn: Conn, source: str | UUID, item: str, named: Sequence[UUID] | None, expected: str
) -> tuple[rows.Source, rows.Item, list[rows.Revision]]:
    """Step 1, one transaction; the rows it is about, with their hashes."""
    async with conn.transaction():
        found, held = await _found(conn, source, item)
        locked = catalog.PurgeSource(found.id, found.connector_type, found.enabled, removed=False)
        await catalog.hold(conn, locked, [held.asset_id], await _now(conn))
        await store_purge.hold(conn, [held.asset_id])
        _, held = await _found(conn, source, item)  # what is current under the locks
        all_of = await rows.revisions(conn, held.asset_id)
        takes = calc.chosen(all_of, held.current_revision_id, named)
        calc.check_digest(all_of, held.current_revision_id, takes, expected)
        fetched = [each for each in takes if calc.state_of(each) == calc.FETCHED]
        if fetched:
            await _refuse_early(conn, fetched)
            ids = [each.id for each in fetched]
            await rows.empty(conn, ids)
            await extraction_purge.unlink(conn, ids)
            await store_purge.forget_revisions(conn, ids)
            await code_manifest.forget_revisions(conn, ids)
    return found, held, takes


async def _late(conn: Conn, ids: Sequence[UUID], content_hash: str) -> str | None:
    """Before one blob is touched, in transactions after step 1: the kind of job it waits for.
    With none, what a job wrote of these revisions after step 1 goes."""
    async with conn.transaction():
        running = await rows.running_job(conn, content_hash, WAITED_FOR)
    if running is not None:
        return running
    async with conn.transaction():
        # A document that an index job wrote late stands until the next one writes the item.
        if await index_purge.names_revision(conn, ids):
            return index_job.JOB_KIND
        for revision_id in ids:
            await inference_store.delete_vectors(conn, revision_id)
        await code_manifest.forget_revisions(conn, ids)
    return None


async def _stored(conn: Conn, store: ContentStore, content_hash: str) -> datetime | bool | None:
    """Steps 2 for one blob. True when nothing of it is left that only removed rows name; else
    when it was last put, or False when that is not what it waits for."""
    before = content_purge.blob_cutoff(await _now(conn))
    try:
        async with conn.transaction():
            if not await rows.needed(conn, content_hash):
                made = await extraction_purge.take_records(conn, content_hash)
                for each in made:  # all looked at before the first is deleted
                    put = await content_purge.unreferenced_since(conn, each)
                    if put is not None and put > before:
                        raise _Waiting(put)
                for each in made:
                    await content_purge.purge_blob(conn, store, each, before)
    except _Waiting as waiting:
        put = waiting.args[0]
        assert isinstance(put, datetime)
        return put
    async with conn.transaction():
        await content_purge.purge_blob(conn, store, content_hash, before)
    async with conn.transaction():
        left = await content_purge.unreferenced_since(conn, content_hash)
        if left is not None:
            return left
        return await rows.needed(conn, content_hash) or not await extraction_purge.has_records(
            conn, content_hash
        )


async def remove(
    settings: Settings,
    source: str | UUID,
    item: str,
    named: Sequence[UUID] | None,
    expected: str,
    *,
    operator: str | None = None,
) -> Removal:
    """Remove the named earlier revisions, or with ``named`` None all of them. ``operator``: who
    is said to have done it, else the database role. :class:`calc.Refused` with nothing changed;
    ``ContentStoreUnavailable`` or a blob under ``unfinished`` leaves a removal that the same call
    finishes."""
    connect = purge.connections(settings)
    store = S3ContentStore(settings, connect)
    async with connect() as conn:
        await conn.set_autocommit(True)
        if operator is None:
            row = await (await conn.execute("SELECT current_user")).fetchone()
            operator = "" if row is None else str(row[0])
        try:
            found, held, takes = await _empty(conn, source, item, named, expected)
        except _LOCKED:
            raise calc.Refused(BUSY) from None
        ids = [each.id for each in takes]
        hashes = _hashes(takes)
        record = {
            "source_id": str(found.id),
            "asset_id": str(held.asset_id),
            "revision_ids": [str(each) for each in ids],
            "operator": operator,
        }
        logger.info("revisions_removing", extra={"fields": record})
        waits: list[datetime] = []
        unfinished: list[UUID] = []
        jobs: set[str] = set()
        for content_hash in hashes:
            holders = [each.id for each in takes if each.content_hash == content_hash]
            try:
                running = await _late(conn, holders, content_hash)
                if running is not None:
                    jobs.add(running)
                left = False if running else await _stored(conn, store, content_hash)
                if left is True:
                    async with conn.transaction():
                        await rows.clear_hash(conn, holders, content_hash)
                    continue
            except _LOCKED:  # step 1 has committed: not finished, and never a refusal
                left = False
            unfinished.extend(holders)
            if isinstance(left, datetime):
                waits.append(left)
        async with conn.transaction():
            elsewhere = await rows.held_elsewhere(conn, hashes, ids)
    done = [each for each in ids if each not in unfinished]
    fields = record | {
        "removed": len(done),
        "unfinished": len(unfinished),
        "held_elsewhere": elsewhere,
    }
    logger.info("revisions_removed", extra={"fields": fields})
    until = _from(max(waits)) if waits else None
    waits_for = next((kind for kind in WAITED_FOR if kind in jobs), None)
    return Removal(found.id, item, done, unfinished, elsewhere, until, waits_for)
