"""The purge of extraction records whose source blob no revision names (``docs/work/M12-6.md``
decision 9; spec D13).

The result of such a record is a copy of purged text. Removing the record leaves that result without
a reference, and ``brain.core.content_purge.purge_blobs``, which runs after this, removes the blob.
The other order would leave a record whose result is lost, for the extract job to make again
(M07-10).

A record goes only when its source blob has no ledger row, or one last put at or before the cutoff:
until then a revision that names the blob may be on its way. A revision that names it later is
pending, and the extract job makes its record again.

It logs nothing (its caller reports the count) and decides nothing about who may see content
(ADR 0003).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

__all__ = ["RECORD_BATCH", "has_records", "made_of", "purge_records", "take_records", "unlink"]

RECORD_BATCH = 1000

# The record's hash is text and the other two columns are char(64): the cast on the record's side
# keeps their indexes usable.
_UNUSED = (
    "NOT EXISTS (SELECT 1 FROM asset_revisions r WHERE r.content_hash = e.content_hash::char(64) "
    "AND r.crawl_status <> 'removed') "
    "AND NOT EXISTS (SELECT 1 FROM content_objects o "
    "WHERE o.content_hash = e.content_hash::char(64) AND o.stored_at > %(before)s)"
)
_PICK = f"SELECT e.id FROM extractions e WHERE {_UNUSED} LIMIT %(batch)s FOR UPDATE SKIP LOCKED"
_DELETE = f"DELETE FROM extractions e WHERE e.id = ANY(%(ids)s) AND {_UNUSED}"


_MADE = (
    "SELECT e.result_hash FROM extractions e "
    "WHERE e.content_hash = ANY(%(hashes)s) AND e.result_hash IS NOT NULL "
    "UNION SELECT p.part_hash FROM extraction_parts p "
    "JOIN extractions e ON e.id = p.extraction_id WHERE e.content_hash = ANY(%(hashes)s)"
)
_TAKE = "DELETE FROM extractions WHERE content_hash = %s"
_HAS = "SELECT EXISTS (SELECT 1 FROM extractions WHERE content_hash = %s)"
_UNLINK = (
    "DELETE FROM revision_extractions WHERE revision_id = ANY(%s)",
    "DELETE FROM extraction_stalls WHERE revision_id = ANY(%s)",
)


async def made_of(conn: psycopg.AsyncConnection[Any], hashes: Sequence[str]) -> list[str]:
    """The blobs that the records of these source blobs name: results and their parts."""
    bound = {"hashes": list(hashes)}
    return [row[0] for row in await (await conn.execute(_MADE, bound)).fetchall()]


async def take_records(conn: psycopg.AsyncConnection[Any], content_hash: str) -> list[str]:
    """In the caller's transaction, for a source blob that no revision needs (M12-111): delete its
    records, and return the blobs that they named. The caller deletes those in the same
    transaction, so that a run that stops leaves the records, which lead the next one to them."""
    made = await made_of(conn, [content_hash])
    await conn.execute(_TAKE, (content_hash,))
    return made


async def has_records(conn: psycopg.AsyncConnection[Any], content_hash: str) -> bool:
    row = await (await conn.execute(_HAS, (content_hash,))).fetchone()
    return row is not None and row[0] is True


async def unlink(conn: psycopg.AsyncConnection[Any], revision_ids: Sequence[UUID]) -> None:
    """In the caller's transaction: the extraction links and stalls of these revisions."""
    for statement in _UNLINK:
        await conn.execute(statement, (list(revision_ids),))


async def purge_records(conn: psycopg.AsyncConnection[Any], before: datetime) -> int:
    """Delete the records no revision needs (``before`` is ``content_purge.blob_cutoff``); return
    how many.

    ``conn`` must not be in a transaction: each batch is its own. The records are checked again
    after they are locked, in a new statement: no link to a locked record can be added, and one
    added before is seen by its revision. A record another transaction holds is left to the next
    run."""
    if conn.info.transaction_status is not TransactionStatus.IDLE:
        raise ValueError("the purge of records needs a connection outside a transaction")
    total = 0
    while True:
        bound: dict[str, Any] = {"before": before, "batch": RECORD_BATCH}
        async with conn.transaction():
            rows = await (await conn.execute(_PICK.encode(), bound)).fetchall()
            bound["ids"] = [row[0] for row in rows]
            deleted = (await conn.execute(_DELETE.encode(), bound)).rowcount if rows else 0
        total += deleted
        if len(rows) < RECORD_BATCH:
            break
    return total
