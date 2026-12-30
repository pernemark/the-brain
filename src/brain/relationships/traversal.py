"""``related``: the breadth-first walk over the relationship graph (spec section 5, D5, D10, D13;
``docs/work/M09-10.md`` D-a to D-j).

Every asset whose id, key or evidence could reach the result is first passed through
``verify_hits`` at the revision it is shown at: the root, each subject, each resolved object and
each evidence asset (at the evidence row's own revision). ``graph_calc`` combines those decisions.
Nothing else here decides who may see anything.

Hidden candidates (M10-21). The candidates of a hop are read as ids, ``hidden_assets`` leaves out
those that are certainly not visible, and rows are read for the rest only. It only leaves out:
every asset that is shown still passes ``verify_hits``.

Bounds. Every capped call is cut into pieces within its cap, in a fixed order (by asset id), so
no refusal or error depends on how much of the graph is hidden: ``store_reads.edges`` gets at
most ``PIECE`` frontier ids and the candidate budget left as its limit;
``store_reads.current_revisions`` at most ``PIECE`` ids; ``verify_hits`` at most ``MAX_HITS``
hits, and no asset twice in one call of ``related``. ``PIECE`` is ``vocab.MAX_EDGES`` and never
above it; with the budget at most ``MAX_EDGES``, a hop's frontier and ids fit one piece, and a
smaller ``PIECE`` (tests only, M09-11) only cuts the same reads finer. The budget of
candidate edges is one fixed constant, cumulative over the hops. ``Edges.truncated`` is never
read: ``more`` says only that a further shown edge exists.

One snapshot. Reads go only through the connection given; nothing here commits, rolls back,
opens a connection or logs. A failing store query propagates.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.principals import Subject
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.hidden_assets import not_hidden
from brain.permissions.hit_verification import MAX_HITS, Hit, verify_hits
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope, answers_for
from brain.permissions.views import VisibleAsset
from brain.relationships import graph_calc, store_reads
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.claims import Edge
from brain.relationships.related_types import EMPTY, Related, RelatedEdge

AConn = psycopg.AsyncConnection[Any]
Clock = Callable[[], datetime]

MAX_DEPTH: Final = 3
MAX_LIMIT: Final = 1000
CANDIDATE_BUDGET: Final = 10_000
PIECE: Final = vocab.MAX_EDGES

if not CANDIDATE_BUDGET <= vocab.MAX_EDGES:  # pragma: no cover - a constant, checked on import
    raise RuntimeError("the candidate budget exceeds MAX_EDGES")
if not 1 <= PIECE <= vocab.MAX_EDGES:  # pragma: no cover - a constant, checked on import
    raise RuntimeError("the piece size must be from 1 to MAX_EDGES")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _check(predicates: object, depth: object, limit: object) -> None:
    if type(depth) is not int or not 1 <= depth <= MAX_DEPTH:
        raise ValueError("depth must be an integer from 1 to 3")
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError("limit must be an integer from 1 to 1000")
    if predicates is not None and (
        type(predicates) is not frozenset or not all(map(vocab.is_predicate, predicates))
    ):
        raise ValueError("predicates must be None or a frozenset of known predicates")


def _pieces[T](items: Sequence[T], size: int) -> Iterator[Sequence[T]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class _Walk:
    """The state of one ``related`` call: what was checked, what was verified, and when each
    verified asset's decision ends."""

    def __init__(
        self,
        conn: AConn,
        subject: Subject,
        scope: EffectiveScope,
        freshness: Freshness,
        cache: DecisionCache | None,
        clock: Clock,
    ) -> None:
        self.conn, self.subject, self.scope = conn, subject, scope
        self.freshness, self.cache, self.clock = freshness, cache, clock
        self.checked: set[UUID] = set()
        self.verified: dict[UUID, VisibleAsset] = {}
        self.until: dict[UUID, datetime] = {}

    async def _verify(self, hits: list[Hit[None]]) -> None:
        """``verify_hits`` in batches of at most ``MAX_HITS``, cut in asset id order."""
        hits.sort(key=lambda hit: hit.asset_id)
        self.checked.update(hit.asset_id for hit in hits)
        for batch in _pieces(hits, MAX_HITS):
            found = await verify_hits(
                self.conn,
                self.subject,
                self.scope,
                list(batch),
                freshness=self.freshness,
                cache=self.cache,
                clock=self.clock,
            )
            for kept in found.hits:
                self.verified[kept.asset.id] = kept.asset
                if found.fresh_until is not None:
                    # The end of this batch: never later than the asset's own (D-j, a safe bound).
                    self.until[kept.asset.id] = found.fresh_until

    async def may_see(self, assets: bytes) -> frozenset[UUID]:
        """The assets that are not certainly hidden, with those already verified in this call."""
        left = await not_hidden(
            self.conn,
            self.subject,
            self.scope,
            assets,
            freshness=self.freshness,
            clock=self.clock,
        )
        return left | self.verified.keys()

    async def _at_current(self, asset_ids: list[UUID]) -> list[Hit[None]]:
        """Hits at each asset's current ``fetched`` revision, read in pieces of ``PIECE`` ids."""
        current: dict[UUID, UUID] = {}
        for piece in _pieces(sorted(asset_ids), PIECE):
            current.update(await store_reads.current_revisions(self.conn, list(piece)))
        self.checked.update(asset_ids)  # an id without a current revision is not visible
        return [
            Hit(asset_id, current[asset_id], None) for asset_id in asset_ids if asset_id in current
        ]

    async def root(self, asset_id: UUID) -> VisibleAsset | None:
        await self._verify(await self._at_current([asset_id]))
        return self.verified.get(asset_id)

    async def check(self, edges: Sequence[Edge]) -> None:
        """Verify every asset of ``edges`` not yet checked in this call (D-a, D-a2)."""
        at_evidence: dict[UUID, UUID] = {}
        for asset_id, revision_id in sorted(
            (row.evidence_asset_id, row.evidence_revision_id) for e in edges for row in e.evidence
        ):
            if asset_id not in self.checked:
                at_evidence.setdefault(asset_id, revision_id)
        ends = {e.subject_asset_id for e in edges}
        ends.update(e.object_asset_id for e in edges if e.object_asset_id is not None)
        rest = sorted(ends - self.checked - at_evidence.keys())
        hits = [Hit(asset_id, revision_id, None) for asset_id, revision_id in at_evidence.items()]
        await self._verify(hits + await self._at_current(rest))

    def fresh_until(self, shown: Sequence[RelatedEdge], root: UUID) -> datetime | None:
        assets = {root}
        for edge in shown:
            assets.update(graph_calc.endpoints(edge))
            assets.update(row.asset.id for row in edge.evidence)
        ends = [self.until[asset_id] for asset_id in assets if asset_id in self.until]
        return min(ends) if ends else None


async def _candidates(
    walk: _Walk, frontier: Sequence[UUID], predicates: frozenset[str] | None, budget: int
) -> tuple[list[Edge], int]:
    """One hop's candidate edges and the budget left. Pieces of at most ``PIECE`` ids.

    The candidates are picked as ids first and counted, hidden ones too. Rows are read only for
    what ``hidden_assets`` leaves, so a hidden candidate costs next to nothing here (M10-21)."""
    found: dict[UUID, Edge] = {}
    pieces = 0
    for piece in _pieces(frontier, PIECE):
        if budget <= 0:
            break
        args: dict[str, Any] = {
            "direction": "both",
            "predicates": predicates,
            "include_rejected": True,
            "limit": budget,
        }
        picked = await store_reads.candidates(walk.conn, list(piece), **args)
        kept = await walk.may_see(picked.assets)
        uncut = picked.count < budget
        read = await store_reads.edges(walk.conn, list(piece), among=kept, uncut=uncut, **args)
        budget -= picked.count
        pieces += 1
        for edge in read.edges:
            found.setdefault(edge.id, edge)
    edges = list(found.values())
    if pieces > 1:  # one read keeps the store's order; pieces are merged into the same order
        edges.sort(key=lambda e: (e.subject_asset_id, e.predicate, e.object_key, e.id))
    return edges, budget


def _nodes(
    root: VisibleAsset, shown: Sequence[RelatedEdge], walk: _Walk
) -> tuple[VisibleAsset, ...]:
    """The root, then every shown endpoint by the hop it was first reached at, then by id."""
    reached: dict[UUID, int] = {}
    for edge in shown:
        for node in graph_calc.endpoints(edge):
            if node != root.id:
                reached[node] = min(reached.get(node, edge.hop), edge.hop)
    order = sorted(reached, key=lambda node: (reached[node], node))
    return (root, *(walk.verified[node] for node in order))


async def related(
    conn: AConn,
    subject: Subject,
    scope: EffectiveScope,
    asset_id: UUID,
    *,
    predicates: frozenset[str] | None,
    depth: int,
    limit: int,
    freshness: Freshness,
    cache: DecisionCache | None = None,
    clock: Clock = _utc_now,
) -> Related:
    """The edges around ``asset_id`` that ``subject`` may see within ``scope``, up to ``depth``
    hops and ``limit`` edges. ``EMPTY`` for every root the run may not see, and for a pair that
    ``answers_for`` refuses (nothing is read). ``ValueError`` (fixed text) for a ``depth``,
    ``limit`` or ``predicates`` out of range, before any read."""
    _check(predicates, depth, limit)
    if not answers_for(subject, scope) or type(asset_id) is not UUID:
        return EMPTY
    budget = CANDIDATE_BUDGET
    if not 1 <= budget <= vocab.MAX_EDGES:
        raise RuntimeError("the candidate budget must be from 1 to MAX_EDGES")
    if not 1 <= PIECE <= vocab.MAX_EDGES:
        raise RuntimeError("the piece size must be from 1 to MAX_EDGES")
    walk = _Walk(conn, subject, scope, freshness, cache, clock)
    root = await walk.root(asset_id)
    if root is None:
        return EMPTY
    shown: list[RelatedEdge] = []
    seen: set[UUID] = set()
    visited = {asset_id}
    frontier: tuple[UUID, ...] = (asset_id,)
    for hop in range(1, depth + 1):
        if not frontier or budget <= 0 or len(shown) > limit:
            break
        if len(frontier) > 2 * (MAX_LIMIT + 1):
            raise RuntimeError("the frontier exceeds its bound")
        edges, budget = await _candidates(walk, frontier, predicates, budget)
        edges = [edge for edge in edges if edge.id not in seen]
        seen.update(edge.id for edge in edges)
        await walk.check(edges)
        taken = graph_calc.shown_edges(edges, walk.verified, hop)[: limit + 1 - len(shown)]
        shown.extend(taken)
        frontier = graph_calc.frontier(taken, visited)
        visited.update(frontier)
    returned = shown[:limit]
    return Related(
        root,
        _nodes(root, returned, walk),
        tuple(returned),
        graph_calc.shown_conflicts(returned),
        len(shown) > limit,
        walk.fresh_until(returned, asset_id),
    )
