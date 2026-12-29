"""What reconcile read of the catalog before it wrote, and the comparison that guards its writes.

Reconcile reads ``discover`` (and may fetch and read permissions) before it holds the source's
checkpoint lock, so a sync can commit in between. ``take`` reads its snapshot. ``source_state`` is
every **live** asset of the source, in **one statement** (one READ COMMITTED statement sees one
snapshot). Deleted assets and tombstones stay in the catalog for good, so a reconcile does not hold
them (``docs/work/M12-81.md``): in their place it holds one change, ``seen_to``. ``lock_asset``
re-reads one asset with ``SELECT ... FOR NO KEY UPDATE`` by ``(source_id, external_id)``, never by a
remembered asset id, and counts its changes in a second statement, after the lock is held, so the
counts it returns are those of the last committed state (a subquery inside the locking statement
could be evaluated against the older snapshot). The lock keeps out every other writer of the asset,
and not a row that refers to it, such as an entry of the index: nothing compared here is in one
(``docs/work/M12-91.md``).

``changed`` says whether anything a sync or reconcile writes to an asset's content or state differs:
the asset id, ``deleted_at``, ``current_revision_id`` and the number of ``asset_changes`` rows.
Every such write goes through ``assets.apply_change`` or ``failures.record_failed``, and both log
a change row. Change rows go only in the purge (``brain.core.catalog.purge``, M12-6), which takes
the checkpoint lock too and exchanges the log of an item for one new row: ``changed`` sees that by
``deleted_at``, the revision or the count. Coverage is not compared: every write of it goes with a
change row. Nor is ``content_lost`` (``docs/work/M12-93.md``): it says why an item is fetched and is
nothing that a write relies on, and nothing here reads it. An extraction or the bucket check can
make it true or false meanwhile, without the item's lock and without a change row.

**Why one number is enough for the deleted items.** ``seen_to`` is the change with the highest
``asset_changes.seq`` of the source's assets. Whoever changes an asset's state logs a change row,
and takes the source's checkpoint lock before that, which it holds to its commit. So the changes of
one source are numbered in the order of their commits: every one that commits after the snapshot has
a higher number than all that the snapshot saw. An asset that is locked and deleted, and whose last
change has at most its number, was therefore deleted at the snapshot and is as it was
(``deleted_before``). It holds for one source only: the change of another source can commit with a
higher number while one of this source waits for its commit, so ``seen_to`` is never the highest
number of the table. ``deleted_at`` cannot say it either: it is the beginning of a transaction and
not its commit. ``tests/test_architecture.py`` (rule ``change-log-writers``) holds who writes the
log, and a test that the sequence gives one number at a time.

**The number counts only while its row is there** (``docs/work/M12-66.md``, amendment after M12-81).
A database that goes back, by a restore or a failover to a replica that lagged behind, gives the
numbers out again, and a reconcile holds no connection that would end with it. So ``seen_to`` has
the ``id`` of the row too, a random one, and ``deleted_before`` looks for it in the same statement:
a database that went back to before that row has lost it, and what gets its number later has another
id. A purge that took the row makes every deleted item count as changed for the rest of the run,
which is the safe side.

Evidence-only writes log none and need none: reconcile records of the evidence it read what it
takes away whatever else changed (``docs/work/M02-5.md``, amendment M02-11 10 d, and
``docs/work/M12-100.md`` decision 7), but for an item whose current evidence is
another row than here and is ``error`` (``evidence``, and ``docs/work/M05-21.md`` decision 1), and
for one whose new content was not stored, which gets only what the read takes away
(``docs/work/M12-95.md`` decision 3).
The age and the status of that evidence are not here: only ``evidence`` may read them, and reconcile
asks it in one ``REPEATABLE READ`` transaction with ``take`` (``docs/work/M05-22.md``).

This module decides nothing about who may see content.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.catalog import pieces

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
class SeenTo:
    """The last change of a source that a snapshot saw: its ``seq`` and the ``id`` of its row; 0 and
    None for a source without one."""

    seq: int
    row_id: UUID | None


@dataclass(frozen=True)
class AssetState:
    """One asset as read. ``revision_status`` and ``revision_source`` describe its current revision
    (None when it has none); ``last_change`` is the kind of its latest logged change;
    ``collection`` is the external id of its stored collection (None when it has none);
    ``coverage`` is the state of its coverage row (None when it has none); ``evidence`` is the id of
    its current evidence (None when it has none). ``content_lost`` says that the platform no longer
    has the content of its current revision (``brain.core.catalog.lost_content``): only a reconcile
    asks that, once for its snapshot, and sets it; from every function here it is False."""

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
    content_lost: bool = False

    @property
    def live(self) -> bool:
        return self.deleted_at is None


def _state(row: tuple[Any, ...]) -> AssetState:
    # The driver's UUIDs are exactly ``UUID`` and are used as they are (M12-70).
    return AssetState(
        row[0],
        row[1],
        row[2],
        row[3],
        int(row[5]),
        row[6],
        row[7],
        row[8],
        row[4],
        row[9],
        row[10],
        row[11],
    )


def _by_external_id(row: tuple[Any, ...]) -> tuple[str, AssetState]:
    state = _state(row)
    return state.external_id, state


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
    """Every live asset of the source by external id, read in one statement and built in pieces."""
    cursor = await conn.execute(
        _STATE + " WHERE a.source_id = %s AND a.deleted_at IS NULL", (source_id,)
    )
    return await pieces.mapped(cursor, _by_external_id)


async def seen_to(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> SeenTo:
    """The change with the highest ``seq`` among those of the source's assets, deleted ones
    included."""
    cursor = await conn.execute(
        "SELECT c.seq, c.id FROM asset_changes c JOIN assets a ON a.id = c.asset_id "
        "WHERE a.source_id = %s ORDER BY c.seq DESC LIMIT 1",
        (source_id,),
    )
    row = await cursor.fetchone()
    return SeenTo(0, None) if row is None else SeenTo(int(row[0]), UUID(str(row[1])))


async def take(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> tuple[SeenTo, dict[str, AssetState]]:
    """``seen_to`` and ``source_state``. The change is read first: if the caller's transaction does
    not give both statements one snapshot, a change between them counts as after the snapshot."""
    last = await seen_to(conn, source_id)
    return last, await source_state(conn, source_id)


async def lock_asset(
    conn: psycopg.AsyncConnection[Any], source_id: UUID, external_id: str
) -> AssetState | None:
    """Lock the asset ``(source_id, external_id)`` and read it; None when it does not exist.

    The lock is held to the end of the caller's transaction, so from here to the commit no other
    transaction can change or delete the row (a purge, M12, takes the checkpoint lock first). A row
    that refers to it can come in between.
    """
    cursor = await conn.execute(
        "SELECT id FROM assets WHERE source_id = %s AND external_id = %s FOR NO KEY UPDATE",
        (source_id, external_id),
    )
    locked = await cursor.fetchone()
    if locked is None:
        return None
    cursor = await conn.execute(_STATE + " WHERE a.id = %s", (locked[0],))
    row = await cursor.fetchone()
    assert row is not None  # locked in this transaction
    return _state(row)


async def deleted_before(
    conn: psycopg.AsyncConnection[Any], now: AssetState | None, seen_to: SeenTo | None
) -> bool:
    """Whether the asset, as ``lock_asset`` returned it in this transaction, is deleted and has not
    changed since the snapshot with ``seen_to``. Without ``seen_to``, when its row is gone, or
    without a change row of its own, it counts as changed."""
    if now is None or now.live or seen_to is None:
        return False
    cursor = await conn.execute(
        "SELECT max(c.seq) <= %s AND EXISTS (SELECT 1 FROM asset_changes s WHERE s.id = %s) "
        "FROM asset_changes c WHERE c.asset_id = %s",
        (seen_to.seq, seen_to.row_id, now.id),
    )
    row = await cursor.fetchone()
    return row is not None and row[0] is True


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


def placed(snapshot: AssetState | None, now: AssetState | None) -> bool:
    """Whether an asset that is not ``changed`` had its collection written alone since the
    snapshot, which leaves no change row (``asset_place``)."""
    return snapshot is not None and now is not None and snapshot.collection != now.collection
