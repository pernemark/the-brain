"""Reads of the relationship store (M09-2). No lock, no transaction of its own, no access decision.

An edge is returned only when its subject asset is live and at least one piece of its evidence is
current: the evidence asset is live and the evidence revision is that asset's current revision with
``crawl_status = 'fetched'`` (standing rule 2). A deleted object asset reads as unresolved.
Who may see an edge, an endpoint or a piece of evidence is decided by the traversal (M09-10);
``current_revisions`` gives the traversal the revision each asset is verified at.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core.exact_types import is_exactly
from brain.extraction.anchor_calc import parse_anchor
from brain.relationships import vocabulary_policy as vocab
from brain.relationships.claims import Edge, Edges, EvidenceRow
from brain.relationships.errors import InvalidClaim

AConn = psycopg.AsyncConnection[Any]
DIRECTIONS = frozenset({"out", "in", "both"})

# The evidence a read may return: its asset is live, the revision is the asset's current one.
_CURRENT = (
    "JOIN assets ea ON ea.id = e.evidence_asset_id AND ea.deleted_at IS NULL "
    "AND ea.current_revision_id = e.evidence_revision_id "
    "JOIN asset_revisions rv ON rv.id = e.evidence_revision_id AND rv.crawl_status = 'fetched'"
)
_STATUS = "(%(rejected)s OR e.review_status <> 'rejected')"
# The relationships an index gives for the ids, and which of them count with a deleted object.
_NEAR = {
    "out": "r.subject_asset_id = ANY(%(ids)s)",
    "in": "r.object_asset_id = ANY(%(ids)s)",
    "both": "(r.subject_asset_id = ANY(%(ids)s) OR r.object_asset_id = ANY(%(ids)s))",
}
_LIVE = {
    "out": "true",
    "in": "o.id IS NOT NULL",
    "both": "(r.subject_asset_id = ANY(%(ids)s) OR o.id IS NOT NULL)",
}


def _picked(direction: str, name: str = "picked", subjects: str = "", ids: bool = False) -> str:
    """The candidate edges, in the order in which a limit cuts them.

    The relationships of the ids are found first, by their indexes alone, and every other row is
    then looked up for each of them: the planner otherwise reads all of ``assets`` for a node
    with many edges, and the time of a hidden edge is what M10-21 keeps small."""
    of = f"FROM relationship_evidence e {_CURRENT} WHERE e.relationship_id = r.id AND {_STATUS}"
    column, join, live = "", "", f"EXISTS (SELECT 1 {of})"
    if ids:  # with the pick, the assets of each edge's current evidence, in the same look
        column = ", ev.evidence"
        join = (
            "CROSS JOIN LATERAL (SELECT string_agg(uuid_send(e.evidence_asset_id), ''::bytea) "
            f"AS evidence {of}) ev "
        )
        live = "ev.evidence IS NOT NULL"
    return (
        f"WITH {name} AS (WITH near AS MATERIALIZED (SELECT r.id, r.subject_asset_id, r.predicate, "
        f"r.object_key, r.object_asset_id FROM relationships r WHERE {_NEAR[direction]} {subjects}"
        "AND (%(predicates)s::text[] IS NULL OR r.predicate = ANY(%(predicates)s))) "
        "SELECT r.id, r.subject_asset_id, r.predicate, r.object_key, "
        f"o.id AS object_asset_id{column} "
        "FROM near r "
        "JOIN LATERAL (SELECT 1 FROM assets s WHERE s.id = r.subject_asset_id "
        "AND s.deleted_at IS NULL OFFSET 0) s ON true "
        "LEFT JOIN LATERAL (SELECT id FROM assets WHERE id = r.object_asset_id "
        f"AND deleted_at IS NULL OFFSET 0) o ON true {join}"
        f"WHERE {_LIVE[direction]} AND {live} "
        "ORDER BY r.subject_asset_id, r.predicate, r.object_key LIMIT %(limit)s) "
    )


def _query(direction: str, among: bool, uncut: bool = False) -> str:
    """The edges and their evidence; with ``among``, only what these assets hold. ``uncut`` says
    that the limit cuts nothing, so other subjects need not be picked at all."""
    target = "p.object_asset_id"
    kept = ""
    subjects = "AND r.subject_asset_id = ANY(%(among)s) " if among and uncut else ""
    if among:
        target = "CASE WHEN p.object_asset_id = ANY(%(among)s) THEN p.object_asset_id END"
        kept = "AND p.subject_asset_id = ANY(%(among)s) AND e.evidence_asset_id = ANY(%(among)s) "
    return (
        f"{_picked(direction, subjects=subjects)}"
        f"SELECT p.id, p.subject_asset_id, p.predicate, p.object_key, {target}, "
        "e.id, e.evidence_asset_id, e.evidence_revision_id, e.anchor, e.method, "
        "e.review_status, e.qualifier, e.score "
        f"FROM picked p JOIN relationship_evidence e ON e.relationship_id = p.id {_CURRENT} "
        f"WHERE {_STATUS} {kept}ORDER BY p.subject_asset_id, p.predicate, p.object_key, "
        "e.evidence_asset_id, e.evidence_revision_id, e.anchor, e.method, e.qualifier NULLS FIRST"
    )


# Every asset of the picked edges, as one value of 16 bytes for each: nothing is made of an id.
_ASSETS = (
    "SELECT count(*), coalesce(string_agg(uuid_send(subject_asset_id) "
    "|| coalesce(uuid_send(object_asset_id), ''::bytea) || evidence, ''::bytea), ''::bytea) "
    "FROM chosen"
)


@dataclass(frozen=True, repr=False)
class Candidates:
    """The edges a read with this limit picks: their number, and every asset they name (ends and
    current evidence), 16 bytes for each, repeats included. No access decision, and nothing here
    is shown."""

    count: int
    assets: bytes

    def __repr__(self) -> str:
        return "<Candidates>"


def _checked(asset_ids: object, direction: object, predicates: object, limit: object) -> list[UUID]:
    if type(asset_ids) is not list and type(asset_ids) is not tuple:
        raise InvalidClaim("the asset ids must be a tuple or list")
    if len(asset_ids) > vocab.MAX_EDGES or not all(is_exactly(a, UUID) for a in asset_ids):
        raise InvalidClaim("the asset ids must be UUIDs, at most MAX_EDGES")
    if type(direction) is not str or direction not in DIRECTIONS:
        raise InvalidClaim("the direction must be out, in or both")
    if predicates is not None and (
        type(predicates) is not frozenset or not all(map(vocab.is_predicate, predicates))
    ):
        raise InvalidClaim("the predicates must be a frozenset of known predicates")
    if type(limit) is not int or not 1 <= limit <= vocab.MAX_EDGES:
        raise InvalidClaim("the limit must be an integer from 1 to MAX_EDGES")
    return list(asset_ids)


async def edges(
    conn: AConn,
    asset_ids: Sequence[UUID],
    *,
    direction: str,
    predicates: frozenset[str] | None = None,
    include_rejected: bool = False,
    limit: int = vocab.MAX_EDGES,
    among: Collection[UUID] | None = None,
    uncut: bool = False,
) -> Edges:
    """The edges of ``asset_ids`` (``out``: they are the subject; ``in``: the resolved object).

    With ``among``, the same ``limit`` edges are picked first, and of them only the edges whose
    subject is in ``among``, with the evidence of those assets and no other object; an edge
    without such evidence is left out. ``truncated`` is then ``False``. ``uncut``: the caller knows
    that ``limit`` cuts no edge of these ids (:func:`candidates` counted fewer); it changes
    nothing but the work."""
    ids = _checked(asset_ids, direction, predicates, limit)
    if not ids:
        return Edges((), False)
    params = _params(ids, predicates, include_rejected, limit + 1 if among is None else limit)
    if among is not None:
        params["among"] = list(among)
    cursor = await conn.execute(_query(direction, among is not None, uncut), params)
    grouped: dict[UUID, list[Any]] = defaultdict(list)
    heads: dict[UUID, tuple[Any, ...]] = {}
    for row in await cursor.fetchall():
        heads.setdefault(row[0], row[:5])
        grouped[row[0]].append(row[5:])
    result = [
        Edge(
            head[0],
            head[1],
            head[2],
            head[3],
            head[4],
            tuple(
                EvidenceRow(e[0], head[0], e[1], e[2], parse_anchor(e[3]), e[4], e[5], e[6], e[7])
                for e in grouped[head[0]]
            ),
        )
        for head in heads.values()
    ]
    return Edges(tuple(result[:limit]), len(result) > limit)


def _params(
    ids: list[UUID], predicates: frozenset[str] | None, rejected: bool, limit: int
) -> dict[str, Any]:
    return {
        "ids": ids,
        "predicates": None if predicates is None else sorted(predicates),
        "rejected": rejected,
        "limit": limit,
    }


async def candidates(
    conn: AConn,
    asset_ids: Sequence[UUID],
    *,
    direction: str,
    predicates: frozenset[str] | None = None,
    include_rejected: bool = False,
    limit: int = vocab.MAX_EDGES,
) -> Candidates:
    """What :func:`edges` picks with these arguments, as ids alone."""
    ids = _checked(asset_ids, direction, predicates, limit)
    if not ids:
        return Candidates(0, b"")
    params = _params(ids, predicates, include_rejected, limit)
    cursor = await conn.execute((_picked(direction, "chosen", ids=True) + _ASSETS).encode(), params)
    row = await cursor.fetchone()
    if row is None:
        raise InvalidClaim("the candidate read gave no row")
    return Candidates(int(row[0]), bytes(row[1]))


# Live assets whose current revision (joined on both ids) is ``fetched``. Ids only: no content.
_CURRENT_REVISIONS = (
    "SELECT a.id, a.current_revision_id FROM assets a "
    "JOIN asset_revisions r ON r.id = a.current_revision_id AND r.asset_id = a.id "
    "WHERE a.id = ANY(%s) AND a.deleted_at IS NULL AND r.crawl_status = 'fetched'"
)


async def current_revisions(conn: AConn, asset_ids: Sequence[UUID]) -> dict[UUID, UUID]:
    """For each live asset of ``asset_ids`` whose current revision is ``fetched``, that revision.

    Other ids are absent. At most ``MAX_EDGES`` ids, each exactly a ``UUID``, in a tuple or list;
    anything else raises ``InvalidClaim`` (fixed text) before any read. No access decision.
    """
    if type(asset_ids) is not list and type(asset_ids) is not tuple:
        raise InvalidClaim("the asset ids must be a tuple or list")
    if len(asset_ids) > vocab.MAX_EDGES or not all(is_exactly(a, UUID) for a in asset_ids):
        raise InvalidClaim("the asset ids must be UUIDs, at most MAX_EDGES")
    if not asset_ids:
        return {}
    cursor = await conn.execute(_CURRENT_REVISIONS.encode(), (list(asset_ids),))
    return {UUID(str(row[0])): UUID(str(row[1])) for row in await cursor.fetchall()}
