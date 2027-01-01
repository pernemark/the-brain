"""The purge of blobs that nothing refers to (``docs/work/M12-6.md`` decision 9; spec D13).

A blob is shared between revisions and sources, so it is removed only when no catalog row refers to
it: ``asset_revisions.content_hash`` of a row that is not ``removed`` (M12-111),
``extractions.result_hash`` and ``extraction_parts.part_hash`` (M07-13: the parts of a large
result). An ``extractions`` row refers to its result, not to its source blob, so its caller first
removes the extraction records whose source blob no revision names
(``brain.extraction.extraction_purge``) and then calls
:func:`purge_blobs`. The work comes from the whole ledger, never from what another step did: it also
collects the blobs of rolled-back batches, crashed extract jobs and lost insert races.

A blob is left alone until its row is ``BLOB_GRACE`` old, so that a job has that long between its
``put`` and the row that refers to the blob. Each blob is one transaction: lock its ledger row with
the age checked, look for references in a new statement, delete the object, delete the row, commit.
A ``put`` of the same bytes waits at its first step until then (``brain.core.content_store``). A
crash after the object leaves a row nothing refers to, and the next run finishes it.

Accepted residuals (``docs/work/M12-29.md`` decision 4): a job that records its reference more than
``BLOB_GRACE`` after its ``put`` can lose the blob, and so can a ``put`` that waited while the purge
lost its process, its database connection or the answer of the store during its one request, since
that request can still land later. ``get`` then raises ``BlobNotFound``; it never gives wrong bytes.
A lost source blob shows as a ``blob_missing`` stall (M07-10) when an extraction has to read it. A
lost result shows nothing, because its ledger row is there. Both last until the same bytes are put
again; the bucket check (``brain.core.content_check``) deletes the row, so that a result is made
again.

It logs nothing (its caller reports the count) and decides nothing about who may see content
(ADR 0003).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus

from brain.core.content_store import ContentStore

__all__ = [
    *("BLOB_GRACE", "BLOB_PAGE", "blob_cutoff", "lock_old_blob", "purge_blob", "purge_blobs"),
    "unreferenced_since",
]

BLOB_GRACE = timedelta(hours=24)
BLOB_PAGE = 1000

# `result_hash` and `part_hash` are text and the ledger's key is char(64): the cast on the ledger's
# side keeps their indexes usable.
_REFERENCED = (
    "(EXISTS (SELECT 1 FROM asset_revisions r WHERE r.content_hash = o.content_hash "
    "AND r.crawl_status <> 'removed') "
    "OR EXISTS (SELECT 1 FROM extractions e WHERE e.result_hash = o.content_hash::text) "
    "OR EXISTS (SELECT 1 FROM extraction_parts p WHERE p.part_hash = o.content_hash::text))"
)
_PAGE = (
    "SELECT o.content_hash FROM content_objects o WHERE o.stored_at <= %(before)s "
    f"AND o.content_hash > %(after)s AND NOT {_REFERENCED} "
    "ORDER BY o.content_hash LIMIT %(page)s"
)
_LOCK = "SELECT 1 FROM content_objects WHERE content_hash = %s AND stored_at <= %s FOR UPDATE"
_IS_REFERENCED = f"SELECT {_REFERENCED} FROM content_objects o WHERE o.content_hash = %s"
_UNREFERENCED = (
    f"SELECT o.stored_at FROM content_objects o WHERE o.content_hash = %s AND NOT {_REFERENCED}"
)


def blob_cutoff(now: datetime) -> datetime:
    """A blob last put after this is left alone. ``now`` is the database's time at the start of the
    run, which wrote ``stored_at`` too; never the process's own clock."""
    return now - BLOB_GRACE


async def purge_blobs(
    conn: psycopg.AsyncConnection[Any], store: ContentStore, before: datetime
) -> int:
    """Delete every blob that nothing refers to and that was last put at or before ``before``
    (:func:`blob_cutoff`); return how many.

    ``conn`` must not be in a transaction: each blob is its own. A failure of the store or the
    database ends the call; the blobs deleted until then stay deleted, and the next run goes on."""
    if conn.info.transaction_status is not TransactionStatus.IDLE:
        raise ValueError("the purge of blobs needs a connection outside a transaction")
    total, after = 0, ""
    while True:
        page = {"before": before, "after": after, "page": BLOB_PAGE}
        async with conn.transaction():
            rows = await (await conn.execute(_PAGE.encode(), page)).fetchall()
        for (content_hash,) in rows:
            total += await purge_blob(conn, store, content_hash, before)
        if len(rows) < BLOB_PAGE:
            break
        after = rows[-1][0]
    return total


async def lock_old_blob(
    conn: psycopg.AsyncConnection[Any], content_hash: str, before: datetime
) -> bool:
    """Lock the blob's row until ``conn``'s transaction ends, if it has one that was last put at or
    before ``before``; a ``put`` of the same bytes then waits at its first step."""
    return await (await conn.execute(_LOCK, (content_hash, before))).fetchone() is not None


async def unreferenced_since(
    conn: psycopg.AsyncConnection[Any], content_hash: str
) -> datetime | None:
    """When the blob was last put, if it has a ledger row that nothing refers to."""
    row = await (await conn.execute(_UNREFERENCED.encode(), (content_hash,))).fetchone()
    return None if row is None else row[0]


async def purge_blob(
    conn: psycopg.AsyncConnection[Any], store: ContentStore, content_hash: str, before: datetime
) -> bool:
    """Delete one blob, as :func:`purge_blobs` does each. Whether it was deleted: not when it was
    put again or gained a reference."""
    async with conn.transaction():
        if not await lock_old_blob(conn, content_hash, before):
            return False
        # A new statement: it sees what was committed while the lock was waited for.
        found = await (await conn.execute(_IS_REFERENCED.encode(), (content_hash,))).fetchone()
        if found is None or found[0]:
            return False
        await store.delete(content_hash, conn)
    return True
