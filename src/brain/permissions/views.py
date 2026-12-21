"""Catalog reads and counts for callers, filtered per asset (spec D5, D9, D13; ADR 0003 rule 2).

The only way code that answers callers (the M10 read operations, the M12 gap report) reads the
catalog or its counts. Every visibility comes from ``brain.permissions.evaluator`` (``decide`` or
``visible``); this module holds its own read queries and decides nothing itself.

- :func:`get_asset`: one asset, or ``None``.
- :func:`visible_assets`: the visible assets of one source, ordered by ``(path, id)``, at most
  ``limit`` (1 to 1000) of them. Candidates are read in pages and each page is filtered before the
  next is read, so a result is never short because invisible assets sort first: fewer than
  ``limit`` results means there is no further visible asset.
- :func:`visible_counts`: per collection (``assets.collection_id``), the visible live assets by
  coverage state and in total. Which assets count comes only from the evaluator; the state is read
  by asset id, so ``indexed`` never means visible, and a visible asset without a state row counts in
  ``total`` only. A collection without a visible asset is left out.

One answer for every invisible case. An asset that is deleted, a tombstone, out of scope, without
evidence, with ``unknown``, ``error`` or stale evidence, without a grant, whose facts could not be
read, and an id that never existed all give the same answer: ``None`` from :func:`get_asset`, and
omission from the lists. A source outside the scope is answered like a source that never existed.
Nothing here returns a reason, an evidence id, a principal or a deletion marker.

Principals. The rule matches the subject's principals, so the functions answer only for the pair
``run_identity.resolve`` builds for a non-empty entitlement: an exact :class:`EffectiveScope`, an
exact :class:`Subject` and ``scope.principals == subject.principals``. Any other pair (an empty
scope from an empty mapping, a scope narrower than its subject) gets the empty answer and nothing
is read, so the principals a decision matches are always exactly ``scope.principals``.

Errors. A failure inside the evaluator is an invisible decision (the uniform answer). A failure of
a query this module runs itself propagates; the caller turns it into a fixed refusal (M10).

One snapshot. Every read goes through the connection given; nothing here opens a connection,
commits, rolls back or ends a transaction, so a caller may read the run identity, the entitlement
and these results in one REPEATABLE READ transaction.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope

Conn = psycopg.AsyncConnection[Any]

MAX_LIMIT: Final = 1000
# Candidates read per query; at least ``limit`` (a page is never smaller than what is asked for).
_MIN_PAGE = 100
_COUNT_PAGE = 1000
STATES: Final = ("discovered", "indexed", "stale", "denied", "skipped", "failed")

# Live assets only (standing rule 2): every query here keeps ``a.deleted_at IS NULL``.
_ASSET_COLUMNS = (
    "SELECT a.id, a.source_id, a.collection_id, a.path, a.title, a.canonical_url, "
    "a.current_revision_id FROM assets a "
)
_ONE_ASSET = _ASSET_COLUMNS + "WHERE a.id = %s AND a.deleted_at IS NULL"
# Paths compare by code point (``COLLATE "C"``), the same order on every deployment.
_ORDER = ' ORDER BY a.path COLLATE "C", a.id LIMIT %s'
_FIRST_PAGE = _ASSET_COLUMNS + "WHERE a.source_id = %s AND a.deleted_at IS NULL" + _ORDER
_NEXT_PAGE = (
    _ASSET_COLUMNS + "WHERE a.source_id = %s AND a.deleted_at IS NULL "
    'AND (a.path COLLATE "C", a.id) > (%s, %s)' + _ORDER
)
# The state of each live asset by asset id; the group is the asset's own collection, never the
# copy the state row holds. No reason is selected.
_COUNT_ROWS = (
    "SELECT a.id, a.collection_id, c.state FROM assets a "
    "LEFT JOIN coverage_items c ON c.asset_id = a.id "
    "WHERE a.source_id = %s AND a.deleted_at IS NULL"
)
_FIRST_COUNT_PAGE = _COUNT_ROWS + " ORDER BY a.id LIMIT %s"
_NEXT_COUNT_PAGE = _COUNT_ROWS + " AND a.id > %s ORDER BY a.id LIMIT %s"
_LIMIT_TEXT = "limit must be a whole number from 1 to 1000"


@dataclass(frozen=True)
class VisibleAsset:
    """What a caller may learn of an asset it may see. No evidence, principal, reason, crawl
    status, deletion marker or timestamp."""

    id: UUID
    source_id: UUID
    collection_id: UUID | None
    path: str
    title: str | None
    canonical_url: str | None
    current_revision_id: UUID | None


@dataclass(frozen=True)
class VisibleCounts:
    """The visible live assets of one collection (None: no collection) by state, and in total.
    No reason."""

    collection_id: UUID | None
    discovered: int
    indexed: int
    stale: int
    denied: int
    skipped: int
    failed: int
    total: int


def _answers(subject: Subject, scope: EffectiveScope) -> bool:
    """Whether this pair is one the functions answer for (see the module text)."""
    return (
        type(scope) is EffectiveScope
        and type(subject) is Subject
        and scope.principals == subject.principals
    )


def _in_scope(subject: Subject, scope: EffectiveScope, source_id: UUID) -> bool:
    return _answers(subject, scope) and type(source_id) is UUID and source_id in scope.sources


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


async def _rows(conn: Conn, query: str, params: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    cursor = await conn.execute(query.encode(), params)
    return [tuple(row) for row in await cursor.fetchall()]


async def get_asset(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
) -> VisibleAsset | None:
    """The asset if ``subject`` may see it within ``scope`` now, else ``None`` (the same ``None``
    for every invisible case and for an id that never existed).

    The row is read first and the decision taken after it, so the decision is never older than
    what is returned."""
    if not _answers(subject, scope) or type(asset_id) is not UUID:
        return None
    found = await _rows(conn, _ONE_ASSET, (asset_id,))
    if len(found) != 1:
        return None
    candidate = _asset(found[0])
    if candidate.id != asset_id or candidate.source_id not in scope.sources:
        return None
    decision = await evaluator.decide(
        conn, subject, scope, asset_id, freshness=freshness, cache=cache
    )
    return candidate if decision.visible else None


async def visible_assets(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    source_id: UUID,
    *,
    limit: int,
    freshness: Freshness,
    cache: DecisionCache | None = None,
) -> list[VisibleAsset]:
    """Up to ``limit`` assets of ``source_id`` that ``subject`` may see, by ``(path, id)``.

    ``limit`` counts visible assets only. ``ValueError`` (fixed text) unless it is exactly an
    ``int`` from 1 to 1000."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(_LIMIT_TEXT)
    if not _in_scope(subject, scope, source_id):
        return []
    page = max(limit, _MIN_PAGE)
    shown: list[VisibleAsset] = []
    found = await _rows(conn, _FIRST_PAGE, (source_id, page))
    while found:
        candidates = [_asset(row) for row in found]
        allowed = await evaluator.visible(
            conn,
            subject,
            scope,
            [candidate.id for candidate in candidates],
            freshness=freshness,
            cache=cache,
        )
        for candidate in candidates:
            if candidate.id in allowed:
                shown.append(candidate)
                if len(shown) == limit:
                    return shown
        if len(found) < page:
            break
        last = candidates[-1]
        found = await _rows(conn, _NEXT_PAGE, (source_id, last.path, last.id, page))
    return shown


async def visible_counts(
    conn: Conn,
    subject: Subject,
    scope: EffectiveScope,
    source_id: UUID,
    *,
    freshness: Freshness,
    cache: DecisionCache | None = None,
) -> list[VisibleCounts]:
    """Per collection of ``source_id``, the assets ``subject`` may see, by coverage state and in
    total; only collections with a visible asset, by collection id (no collection first)."""
    if not _in_scope(subject, scope, source_id):
        return []
    tallies: dict[UUID | None, list[int]] = {}
    found = await _rows(conn, _FIRST_COUNT_PAGE, (source_id, _COUNT_PAGE))
    while found:
        allowed = await evaluator.visible(
            conn,
            subject,
            scope,
            [UUID(str(row[0])) for row in found],
            freshness=freshness,
            cache=cache,
        )
        for asset_id, collection_id, state in found:
            if UUID(str(asset_id)) not in allowed:
                continue
            tally = tallies.setdefault(_uuid(collection_id), [0] * (len(STATES) + 1))
            if state in STATES:
                tally[STATES.index(state)] += 1
            tally[-1] += 1
        if len(found) < _COUNT_PAGE:
            break
        after = found[-1][0]
        found = await _rows(conn, _NEXT_COUNT_PAGE, (source_id, after, _COUNT_PAGE))
    ordered = sorted(tallies, key=lambda key: (key is not None, key or UUID(int=0)))
    return [VisibleCounts(key, *tallies[key]) for key in ordered]
