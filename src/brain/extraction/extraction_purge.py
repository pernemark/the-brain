"""The purge of extraction records whose source blob no revision names (``docs/work/M12-6.md``
decision 9; spec D13).

The result of such a record is a copy of purged text. Removing the record leaves that result without
a reference, and ``brain.core.content_purge.purge_blobs``, which runs after this, removes the blob.
The other order would leave a record whose result is lost, for the extract job to make again
(M07-10).

A record goes only when its source blob has no ledger row, or one last put at or before the cutoff:
until then a revision that names the blob may be on its way. A revision that names it later is
pending, and the extract job makes its record again.

It logs a count only. It decides nothing about who may see content (ADR 0003).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

__all__ = ["RECORD_BATCH", "purge_records"]

logger = logging.getLogger(__name__)

RECORD_BATCH = 1000

# The record's hash is text and the other two columns are char(64): the cast on the record's side
# keeps their indexes usable.
_UNUSED = (
    "NOT EXISTS (SELECT 1 FROM asset_revisions r WHERE r.content_hash = e.content_hash::char(64)) "
    "AND NOT EXISTS (SELECT 1 FROM content_objects o "
    "WHERE o.content_hash = e.content_hash::char(64) AND o.stored_at > %(before)s)"
)
_PICK = f"SELECT e.id FROM extractions e WHERE {_UNUSED} LIMIT %(batch)s FOR UPDATE SKIP LOCKED"
_DELETE = f"DELETE FROM extractions e WHERE e.id = ANY(%(ids)s) AND {_UNUSED}"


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
    logger.info("extraction records purged", extra={"fields": {"count": total}})
    return total
