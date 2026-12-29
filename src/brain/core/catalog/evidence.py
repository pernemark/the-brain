"""Raw permission evidence, as a connector reported it (spec D5, ADR 0003 rule 2).

This is the only module in ``brain.core`` that names the evidence table. It stores what it is
given and moves ``assets.current_evidence_id``; it never interprets a principal. Who may see content
is decided only in ``brain.permissions``, from this evidence. Unknown evidence means no access:
a NULL ``current_evidence_id``, a status of ``unknown`` or ``error``, and a ``known`` status with no
principals all read as no access. Nothing here grants anything.

**Which read is current** (``docs/work/M12-28.md``). ``read_at`` orders the reads of an asset, and
it is a clock's: after a step back, or between two hosts, a later read can have the earlier time. So
the engine records what it read through :func:`record_known`: a ``known`` read that does not become
current and lacks a principal of the ``known`` evidence that stays is taken for a narrowing, and the
asset gets ``unknown`` evidence. It is hidden until a read dated at or after that row. The rule asks
no clock, because the times alone do not tell a late report from a step back.

Still open: a read that *does* become current is not compared. Of two runs that overlap, on hosts
with different clocks or with a step back between their reads, the first can read the old grant with
the later ``read_at`` and write it after the second wrote the narrowing: the old grant is then
current until the asset's next evidence read. Closing it needs an order that is not from the clocks.

Nothing in this module logs, and no error message carries a principal or a database row.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import pieces
from brain.core.catalog.errors import CatalogError, InvalidInput, UnknownAsset
from brain.core.catalog.evidence_values import STATUSES, checked_read_at
from brain.core.catalog.evidence_values import CurrentEvidence as CurrentEvidence
from brain.core.catalog.evidence_values import RecordedEvidence as RecordedEvidence
from brain.core.catalog.evidence_values import lacks_a_principal as lacks_a_principal
from brain.core.catalog.evidence_values import validated_principals as validated_principals
from brain.core.connector_known import evidence_digest

# Whether an asset ``a`` of the surrounding query has evidence, current or not (the purge asks).
HAS_EVIDENCE = "EXISTS (SELECT 1 FROM permission_evidence p WHERE p.asset_id = a.id)"


async def _write(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    status: str,
    stored: list[str],
    read_at: datetime,
    *,
    not_before_current: bool,
) -> RecordedEvidence:
    """Insert the row and move the pointer, under the asset row lock (one transaction).

    Only a row that becomes current names the text it was recorded for, the current revision, and
    only if that is ``fetched`` and the item is not deleted (``docs/work/M10-17.md`` decision 3).
    With ``not_before_current`` the stored ``read_at`` is the later of ``read_at`` and the current
    evidence's, so the row is always the same-or-newer and always becomes current.
    """
    try:
        async with conn.transaction():
            # Lock first, then read the evidence in a second statement: a join under the lock would
            # keep the row from before a concurrent writer's commit. This lock is enough: whoever
            # writes an asset's evidence holds it or a stronger one, and a foreign key reads none.
            cursor = await conn.execute(
                "SELECT current_evidence_id FROM assets WHERE id = %s FOR NO KEY UPDATE",
                (asset_id,),
            )
            locked = await cursor.fetchone()
            if locked is None:
                raise UnknownAsset("unknown asset")
            current_read_at = None
            if locked[0] is not None:
                cursor = await conn.execute(
                    "SELECT read_at FROM permission_evidence WHERE id = %s", (locked[0],)
                )
                current = await cursor.fetchone()
                current_read_at = None if current is None else current[0]
            if not_before_current and current_read_at is not None:
                read_at = max(read_at, current_read_at)
            is_current = current_read_at is None or read_at >= current_read_at
            cursor = await conn.execute(
                "INSERT INTO permission_evidence (asset_id, status, principals, read_at, "
                "revision_id) VALUES (%s, %s, %s, %s, (SELECT r.id FROM assets a "
                "JOIN asset_revisions r ON r.asset_id = a.id AND r.id = a.current_revision_id "
                "AND r.crawl_status = 'fetched' WHERE a.id = %s AND a.deleted_at IS NULL AND %s)) "
                "RETURNING id",
                (asset_id, status, stored, read_at, asset_id, is_current),
            )
            row = await cursor.fetchone()
            assert row is not None
            if is_current:
                await conn.execute(
                    "UPDATE assets SET current_evidence_id = %s WHERE id = %s", (row[0], asset_id)
                )
    except psycopg.errors.IntegrityError:
        # The driver's text echoes the failing row, principals included: say nothing of it.
        raise CatalogError("the database rejected the evidence") from None
    return RecordedEvidence(row[0], is_current)


async def current_of_source(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> dict[UUID, CurrentEvidence]:
    """Status and ``read_at`` of the current evidence of every live asset of the source, by asset
    id. An asset without evidence is not in it."""
    cursor = await conn.execute(
        "SELECT a.id, e.status, e.read_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.deleted_at IS NULL",
        (source_id,),
    )
    return await pieces.mapped(cursor, lambda row: (row[0], CurrentEvidence(row[1], row[2])))


async def count_unreadable(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> dict[tuple[UUID | None, str | None], int]:
    """**Operator-only** (``gap_counts`` calls it, rule ``source-overview``): how many live, fetched
    items have current evidence that is not ``known``, by collection and status (None: no row)."""
    cursor = await conn.execute(
        "SELECT a.collection_id, e.status, count(*) FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id AND r.asset_id = a.id AND r.crawl_status = 'fetched' "
        "LEFT JOIN permission_evidence e ON e.id = a.current_evidence_id AND e.asset_id = a.id "
        "WHERE a.source_id = %s AND a.deleted_at IS NULL AND e.status IS DISTINCT FROM 'known' "
        "GROUP BY a.collection_id, e.status",
        (source_id,),
    )
    return {(row[0], row[1]): row[2] for row in await cursor.fetchall()}


async def granting_digests(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, asset_ids: list[UUID]
) -> dict[UUID, str]:
    """The digest of the principals of the current evidence, for those of the source's
    ``asset_ids`` whose current evidence is ``known`` with at least one principal
    (``docs/work/M04-27.md``). The principals themselves do not leave this function.
    """
    cursor = await conn.execute(
        "SELECT a.id, e.principals FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id AND e.asset_id = a.id "
        "WHERE a.source_id = %s AND a.id = ANY(%s) AND e.status = 'known'",
        (source_id, asset_ids),
    )
    return {row[0]: evidence_digest(row[1]) for row in await cursor.fetchall() if row[1]}


async def known_asset(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str
) -> UUID | None:
    """The live asset of this name if its current evidence is ``known``; read without a lock."""
    cursor = await conn.execute(
        "SELECT a.id FROM assets a JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.external_id = %s AND a.deleted_at IS NULL "
        "AND e.status = 'known'",
        (source_id, external_id),
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def is_error(conn: psycopg.AsyncConnection[Any], evidence_id: UUID) -> bool:
    """Whether the row ``evidence_id`` has the status ``error``. Rows never change, so the answer
    for an asset's current evidence holds as long as the caller's lock on the asset does."""
    cursor = await conn.execute(
        "SELECT status = 'error' FROM permission_evidence WHERE id = %s", (evidence_id,)
    )
    row = await cursor.fetchone()
    return row is not None and row[0] is True


async def hidden_since_retirement(conn: psycopg.AsyncConnection[Any], asset_id: UUID) -> bool:
    """Whether the current evidence of the asset is ``error`` and was recorded after its collection
    was retired (``docs/work/M12-96.md``). Whatever is not certain is a no: no evidence, no
    collection or none that is there and retired, the same time. The caller has locked the row of
    the collection and the asset, so the answer holds until it commits."""
    cursor = await conn.execute(
        "SELECT e.status = 'error' AND e.recorded_at > c.retired_at FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id AND e.asset_id = a.id "
        "JOIN collections c ON c.id = a.collection_id AND c.source_id = a.source_id "
        "WHERE a.id = %s",
        (asset_id,),
    )
    row = await cursor.fetchone()
    return row is not None and row[0] is True


async def record(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    status: str,
    principals: Collection[str],
    read_at: datetime,
) -> RecordedEvidence:
    """Store one read of an asset's permissions and make it the asset's current evidence.

    The row and the pointer change in one transaction. A read older than the one already current
    is stored but does not become current, so a late, stale report cannot undo a newer one
    (for example a revocation). Principals other than ``known`` evidence must be empty. The engine
    does not leave it at that when the current evidence grants more: :func:`record_known`.
    """
    if type(status) is not str or status not in STATUSES:  # exact str: no foreign __eq__
        raise InvalidInput("unknown evidence status")
    stored = validated_principals(principals)
    if status != "known" and stored:
        raise InvalidInput("principals are only stored with status known")
    read_at = checked_read_at(read_at)
    return await _write(conn, asset_id, status, stored, read_at, not_before_current=False)


async def record_known(
    conn: psycopg.AsyncConnection[Any],
    asset_id: UUID,
    principals: Collection[str],
    read_at: datetime,
    now: datetime,
) -> RecordedEvidence:
    """Store one ``known`` read; never leave a grant current that it does not confirm.

    :func:`record`, and if the read did not become current while the current evidence is ``known``
    with a principal that the read lacks, ``unknown`` evidence through :func:`record_unreadable`
    (dated the later of ``now``, the platform's clock at the read, and the current ``read_at``).
    All in one transaction, under the asset row lock that ``record`` takes and the transaction
    keeps. Any other current evidence stays, so a late report never undoes a newer revocation.
    Returns what became of the read itself.
    """
    async with conn.transaction():
        recorded = await record(conn, asset_id, "known", principals, read_at)
        if not recorded.is_current:
            held = await known_principals(conn, asset_id)
            if held is not None and lacks_a_principal(principals, held):
                await record_unreadable(conn, asset_id, "unknown", now)
    return recorded


async def known_principals(conn: psycopg.AsyncConnection[Any], asset_id: UUID) -> list[str] | None:
    """The principals of the current evidence if it is ``known``.

    The caller holds the asset row. No principal goes into a log record or an error."""
    cursor = await conn.execute(
        "SELECT e.principals FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.id = %s AND e.status = 'known'",
        (asset_id,),
    )
    row = await cursor.fetchone()
    return None if row is None else row[0]


async def record_unreadable(
    conn: psycopg.AsyncConnection[Any], asset_id: UUID, status: str, now: datetime
) -> RecordedEvidence:
    """Record that the permissions could not be read: ``unknown`` or ``error``, no principals.

    The stored ``read_at`` is ``max(now, read_at of the current evidence)``, computed under the
    asset row lock, so this evidence is the same-or-newer than whatever is current and becomes
    current every time, whatever the clock skew between a connector and the platform and whatever
    concurrent writers do. A failure after a grant therefore never leaves the old grant current.
    This is liveness only, never exposure: unknown evidence reads as no access (D5). ``now`` is the
    platform's clock; like ``record``, a ``now`` in the future of the real clock is refused.

    It does not call :func:`record`: the two share only the private writer.
    """
    if type(status) is not str or status not in ("unknown", "error"):
        raise InvalidInput("unreadable evidence is unknown or error")
    return await _write(conn, asset_id, status, [], checked_read_at(now), not_before_current=True)


async def forget(conn: psycopg.AsyncConnection[Any], asset_ids: Collection[UUID]) -> None:
    """In the caller's transaction: delete every evidence row of these purged assets and clear
    their pointer (``docs/work/M12-6.md`` decision 5). No evidence means no access.

    The caller holds the asset rows and has deleted their revisions, so none names a row here."""
    ids = list(asset_ids)
    await conn.execute(
        "UPDATE assets SET current_evidence_id = NULL "
        "WHERE id = ANY(%s) AND current_evidence_id IS NOT NULL",
        (ids,),
    )
    await conn.execute("DELETE FROM permission_evidence WHERE asset_id = ANY(%s)", (ids,))


async def naming_new(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, reads: Mapping[str, Collection[str]]
) -> dict[str, tuple[str, ...]]:
    """Those of the reads, by external id, that name somebody whom the current ``known`` evidence
    of the item lacks, or whose item has none (``docs/work/M12-100.md`` decision 1), each with whom
    that evidence names. One statement. It only saves a question: what is recorded is decided under
    the asset's lock."""
    cursor = await conn.execute(
        "SELECT a.external_id, e.principals FROM assets a "
        "JOIN permission_evidence e ON e.id = a.current_evidence_id "
        "WHERE a.source_id = %s AND a.external_id = ANY(%s) AND e.status = 'known'",
        (source_id, list(reads)),
    )
    held = {row[0]: row[1] for row in await cursor.fetchall()}
    return {
        ext: tuple(held.get(ext, ()))
        for ext, read in reads.items()
        if ext not in held or lacks_a_principal(held[ext], read)
    }
