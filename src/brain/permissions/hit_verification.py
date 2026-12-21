"""Per-hit verification for every search path (spec D5, D6, D13; ``docs/work/M08-2.md`` D-a, D-b,
D-h).

The search index and code search are derived copies and never the permission authority. Every
candidate hit they return passes through :func:`verify_hits` before anything about it is used.
A hit is kept only when all of these hold, on the catalog alone:

- the asset is live, and its source is enabled and in ``scope.sources``;
- the hit's revision is the asset's current revision, and that revision is ``fetched`` (a hit on
  an older revision is dropped even when the asset is visible: the source may have removed that
  text);
- ``brain.permissions.evaluator`` finds the asset visible now (the rule decides, not this module).

The rows are read first and the decision taken after, so a decision is never older than the row
it returns. A kept hit carries the catalog's row (:class:`~brain.permissions.views.VisibleAsset`)
and its own payload; the title, path and link of a result come from that row, never from the
index.

Nothing about a dropped hit leaves this function: not its payload, id, number or reason, and
nothing is logged. A list of invisible hits, of hits for ids that never existed, of malformed
hits and an empty list all give the same answer. A pair that ``scope_policy.answers_for`` refuses
gets that answer before anything is read.

Errors. A failure inside the evaluator is an invisible decision (the same empty answer). A failure
of the query this module runs itself propagates; the caller turns it into one fixed error. Reads
go through the connection given only: nothing here commits, rolls back or opens a connection.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope, answers_for
from brain.permissions.views import VisibleAsset

Conn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_HITS: Final = 1000
_HITS_TEXT = "hits must be a list or tuple of at most 1000 hits"

# Live assets of enabled sources in scope whose current revision (joined on both ids, so a pointer
# names only the asset's own revision) is ``fetched``. No status, evidence or deletion marker is
# selected.
_ROWS = (
    "SELECT a.id, a.source_id, a.collection_id, a.path, a.title, a.canonical_url, "
    "a.current_revision_id FROM assets a "
    "JOIN sources s ON s.id = a.source_id "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE a.id = ANY(%s) AND a.source_id = ANY(%s) AND a.deleted_at IS NULL AND s.enabled "
    "AND r.crawl_status = 'fetched'"
)


@dataclass(frozen=True)
class Hit[T]:
    """One candidate from an index: the asset, the revision its payload came from, and an opaque
    payload (a snippet, highlight or anchor)."""

    asset_id: UUID
    revision_id: UUID
    payload: T


@dataclass(frozen=True)
class VerifiedHit[T]:
    """A kept hit: the catalog's row, read in the same call, and the hit's payload.
    ``asset.current_revision_id`` is the hit's revision."""

    asset: VisibleAsset
    payload: T


@dataclass(frozen=True)
class Verified[T]:
    """The kept hits in input order, and the earliest end of freshness among them (``None`` with
    no hits). ``fresh_until`` bounds any later reuse; it is never put in a response."""

    hits: tuple[VerifiedHit[T], ...]
    fresh_until: datetime | None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _uuid(value: object) -> UUID | None:
    return None if value is None else UUID(str(value))


def _asset(row: Sequence[Any]) -> VisibleAsset:
    asset_id, source_id, collection_id, path, title, url, revision_id = row
    return VisibleAsset(
        UUID(str(asset_id)),
        UUID(str(source_id)),
        _uuid(collection_id),
        str(path),
        None if title is None else str(title),
        None if url is None else str(url),
        _uuid(revision_id),
    )


def _well_formed(hit: object) -> bool:
    return type(hit) is Hit and type(hit.asset_id) is UUID and type(hit.revision_id) is UUID


async def _rows(conn: Conn, asset_ids: list[UUID], sources: list[UUID]) -> dict[UUID, VisibleAsset]:
    cursor = await conn.execute(_ROWS.encode(), (asset_ids, sources))
    found = [_asset(row) for row in await cursor.fetchall()]
    return {asset.id: asset for asset in found}


async def verify_hits[T](
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    hits: Sequence[Hit[T]],
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> Verified[T]:
    """The hits ``subject`` may see within ``scope`` now, in input order, each with its catalog
    row. ``ValueError`` (fixed text) when ``hits`` is not exactly a ``list`` or ``tuple`` or holds
    more than :data:`MAX_HITS`, before any read."""
    if type(hits) is not list and type(hits) is not tuple:
        raise ValueError(_HITS_TEXT)
    if len(hits) > MAX_HITS:
        raise ValueError(_HITS_TEXT)
    candidates = [hit for hit in hits if _well_formed(hit)]
    if not answers_for(subject, scope) or not scope.sources or not candidates:
        return Verified((), None)
    wanted = list(dict.fromkeys(hit.asset_id for hit in candidates))
    rows = await _rows(conn, wanted, list(scope.sources))
    if not rows:
        return Verified((), None)
    until = await evaluator.visible_until(
        conn, subject, scope, list(rows), freshness=freshness, cache=cache, clock=clock
    )
    kept = tuple(
        VerifiedHit(rows[hit.asset_id], hit.payload)
        for hit in candidates
        if hit.asset_id in rows
        and hit.asset_id in until
        and rows[hit.asset_id].current_revision_id == hit.revision_id
    )
    if not kept:
        return Verified((), None)
    return Verified(kept, min(until[hit.asset.id] for hit in kept))
