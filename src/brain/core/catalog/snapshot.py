"""What reconcile read of the catalog before it wrote, and the comparison that guards its writes.

Reconcile reads ``discover`` (and may fetch and read permissions) before it holds the source's
checkpoint lock, so a sync can commit in between. ``source_state`` is its snapshot: every asset of
the source, deleted ones and tombstones included, in **one statement** (one READ COMMITTED
statement sees one snapshot). ``lock_asset`` re-reads one asset with ``SELECT ... FOR UPDATE`` by
``(source_id, external_id)``, never by a remembered asset id, and counts its changes in a second
statement, after the lock is held, so the counts it returns are those of the last committed state
(a subquery inside the locking statement could be evaluated against the older snapshot).

``changed`` says whether anything a sync or reconcile writes to an asset's content or state differs:
the asset id, ``deleted_at``, ``current_revision_id`` and the number of ``asset_changes`` rows.
Every such write goes through ``assets.apply_change`` or ``failures.record_failed``, and both log
a change row. Change rows go only in the purge (``brain.core.catalog.purge``, M12-6), which takes
the checkpoint lock too and exchanges the log of an item for one new row: ``changed`` sees that by
``deleted_at``, the revision or the count, and could miss it only for an item that was deleted and
had no revision, so nothing of it is lost or shown. Coverage is not compared: every write of it
goes with a change row.
Evidence-only writes log none and need none: reconcile records the evidence it read whatever else
changed (``docs/work/M02-5.md``, amendment M02-11 10 d), but for an item whose current evidence is
another row than here and is ``error`` (``evidence``, and ``docs/work/M05-21.md`` decision 1).
The age and the status of that evidence are not here: only ``evidence`` may read them, and reconcile
asks it in one ``REPEATABLE READ`` transaction with ``source_state`` (``docs/work/M05-22.md``).

This module decides nothing about who may see content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

_STATE = (
    "SELECT a.id, a.external_id, a.deleted_at, a.current_revision_id, a.path, "
    "(SELECT count(*) FROM asset_changes c WHERE c.asset_id = a.id), "
    "r.crawl_status, r.source_revision, "
    "(SELECT c.kind FROM asset_changes c WHERE c.asset_id = a.id "
    " ORDER BY c.seq DESC LIMIT 1), "
    "k.external_id, v.state, a.current_evidence_id "
    "FROM assets a LEFT JOIN asset_revisions r "
    "ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "LEFT JOIN collections k ON k.id = a.collection_id AND k.source_id = a.source_id "
    "LEFT JOIN coverage_items v ON v.asset_id = a.id"
)


@dataclass(frozen=True)
class AssetState:
    """One asset as read. ``revision_status`` and ``revision_source`` describe its current revision
    (None when it has none); ``last_change`` is the kind of its latest logged change;
    ``collection`` is the external id of its stored collection (None when it has none);
    ``coverage`` is the state of its coverage row (None when it has none); ``evidence`` is the id of
    its current evidence (None when it has none)."""

    id: UUID
    external_id: str
    deleted_at: datetime | None
    current_revision_id: UUID | None
    changes: int
    revision_status: str | None
    revision_source: str | None
    last_change: str | None
    path: str
    collection: str | None
    coverage: str | None
    evidence: UUID | None

    @property
    def live(self) -> bool:
        return self.deleted_at is None


def _state(row: tuple[Any, ...]) -> AssetState:
    return AssetState(
        UUID(str(row[0])),
        row[1],
        row[2],
        None if row[3] is None else UUID(str(row[3])),
        int(row[5]),
        row[6],
        row[7],
        row[8],
        row[4],
        row[9],
        row[10],
        None if row[11] is None else UUID(str(row[11])),
    )


async def key_logged(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str, change_key: str
) -> bool:
    """Whether the asset ``(source_id, external_id)`` already has ``change_key`` in its change log
    (a replay). Read without a lock: the caller holds the source's checkpoint lock."""
    cursor = await conn.execute(
        "SELECT 1 FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s AND a.external_id = %s AND c.change_key = %s",
        (source_id, external_id, change_key),
    )
    return await cursor.fetchone() is not None


async def source_state(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> dict[str, AssetState]:
    """Every asset of the source by external id, read in one statement."""
    cursor = await conn.execute(_STATE + " WHERE a.source_id = %s", (source_id,))
    return {state.external_id: state for state in map(_state, await cursor.fetchall())}


async def lock_asset(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str
) -> AssetState | None:
    """Lock the asset ``(source_id, external_id)`` and read it; None when it does not exist.

    The lock is held to the end of the caller's transaction, so from here to the commit no other
    transaction can change or delete the row (a purge, M12, takes the checkpoint lock first).
    """
    cursor = await conn.execute(
        "SELECT id FROM assets WHERE source_id = %s AND external_id = %s FOR UPDATE",
        (source_id, external_id),
    )
    locked = await cursor.fetchone()
    if locked is None:
        return None
    cursor = await conn.execute(_STATE + " WHERE a.id = %s", (locked[0],))
    row = await cursor.fetchone()
    assert row is not None  # locked in this transaction
    return _state(row)


def changed(snapshot: AssetState | None, now: AssetState | None) -> bool:
    """True if the asset is not as the snapshot held it: created, gone, re-created under another
    id, deleted or restored, another current revision, or another number of change rows."""
    if snapshot is None or now is None:
        return snapshot is not now  # absent in both: nothing happened
    return (
        snapshot.id != now.id
        or snapshot.deleted_at != now.deleted_at
        or snapshot.current_revision_id != now.current_revision_id
        or snapshot.changes != now.changes
    )
