"""What one source holds and what is missing, per collection, for operator code (M12-3; spec D9).

**Operator-only and unfiltered**: every live item is counted, whatever its permission evidence
says, because a denied or failed item is a gap that nobody may see. It is never a caller's answer:
only ``brain.operations`` (and ``brain.testing``) imports this module; the architecture rule
``source-overview`` enforces it. Callers get ``brain.permissions.views.visible_counts``.

A reason is given only when it is a code (``engine_reasons.is_class_name``). A connector chooses the
reason of a skipped item, so any other text is counted as :data:`OTHER` and never leaves. No item
is named: no id, external id, path, title, principal or evidence of one is read out.

:func:`read` makes several queries on the caller's connection and writes nothing. The caller
supplies one ``REPEATABLE READ`` transaction, so that their answers agree.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.coverage import CollectionCounts, counts
from brain.core.engine_reasons import is_class_name

__all__ = ["OTHER", "CollectionGaps", "FinishedPass", "ReasonCount", "SourceGaps", "read"]

OTHER: Final = "other"

_PASS = "SELECT finished_at, partial FROM coverage_sources WHERE source_id = %s"
_COLLECTIONS = "SELECT id, external_id, name FROM collections WHERE source_id = %s"
# The group is the item's own collection, as in the counts, never the copy the state row holds.
# `discovered` and `indexed` never have a reason (a CHECK of the table).
_REASONS = (
    "SELECT a.collection_id, c.state, c.reason, count(*) FROM assets a "
    "JOIN coverage_items c ON c.asset_id = a.id "
    "WHERE a.source_id = %s AND a.deleted_at IS NULL AND c.state NOT IN ('discovered', 'indexed') "
    "GROUP BY a.collection_id, c.state, c.reason"
)


@dataclass(frozen=True)
class FinishedPass:
    """The source's latest finished pass; ``partial``: it did not observe the whole source."""

    finished_at: datetime
    partial: bool


@dataclass(frozen=True)
class ReasonCount:
    """How many items are in ``state`` for ``reason``, a code or :data:`OTHER`."""

    state: str
    reason: str
    items: int


@dataclass(frozen=True, repr=False)
class CollectionGaps:
    """One collection (``external_id`` and ``name`` None: the items without a collection)."""

    external_id: str | None
    name: str | None
    counts: CollectionCounts
    reasons: tuple[ReasonCount, ...]

    def __repr__(self) -> str:
        return f"<CollectionGaps {self.counts.collection_id}>"


@dataclass(frozen=True, repr=False)
class SourceGaps:
    """A source: its latest finished pass (None: it has finished none) and each collection that
    has a live item."""

    source_id: UUID
    last_pass: FinishedPass | None
    collections: tuple[CollectionGaps, ...]

    def __repr__(self) -> str:
        return f"<SourceGaps {self.source_id}>"


async def _rows(
    conn: psycopg.AsyncConnection[Any], query: str, source_id: UUID
) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(query.encode(), (source_id,))
    return await cursor.fetchall()


async def _reasons(
    conn: psycopg.AsyncConnection[Any], source_id: UUID
) -> dict[UUID | None, tuple[ReasonCount, ...]]:
    tallies: dict[UUID | None, Counter[tuple[str, str]]] = {}
    for collection_id, state, reason, items in await _rows(conn, _REASONS, source_id):
        code = reason if is_class_name(reason) else OTHER
        tallies.setdefault(collection_id, Counter())[state, code] += items
    return {
        collection_id: tuple(ReasonCount(*key, items) for key, items in sorted(tally.items()))
        for collection_id, tally in tallies.items()
    }


async def read(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> SourceGaps:
    """The counts, reasons and latest finished pass of one source. **Operator-only and
    unfiltered.** An unknown id reads as a source with no pass and no collection."""
    passes = await _rows(conn, _PASS, source_id)
    names = {row[0]: (row[1], row[2]) for row in await _rows(conn, _COLLECTIONS, source_id)}
    reasons = await _reasons(conn, source_id)
    found = []
    for each in await counts(conn, source_id):
        key = each.collection_id
        external_id, name = (None, None) if key is None else names.get(key, (None, None))
        found.append(CollectionGaps(external_id, name, each, reasons.get(key, ())))
    return SourceGaps(source_id, FinishedPass(*passes[0]) if passes else None, tuple(found))
