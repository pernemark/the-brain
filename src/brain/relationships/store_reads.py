"""Reads of the relationship store (M09-2). No lock, no transaction of its own, no access decision.

An edge is returned only when its subject asset is live and at least one piece of its evidence is
current: the evidence asset is live and the evidence revision is that asset's current revision with
``crawl_status = 'fetched'`` (standing rule 2). A deleted object asset reads as unresolved.
Who may see an edge, an endpoint or a piece of evidence is decided by the traversal (M09-10);
``current_revisions`` gives the traversal the revision each asset is verified at.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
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
_WHERE = {
    "out": "r.subject_asset_id = ANY(%(ids)s)",
    "in": "r.object_asset_id = ANY(%(ids)s) AND o.deleted_at IS NULL",
    "both": (
        "(r.subject_asset_id = ANY(%(ids)s) "
        "OR (r.object_asset_id = ANY(%(ids)s) AND o.deleted_at IS NULL))"
    ),
}


def _query(direction: str) -> str:
    return (
        "WITH picked AS (SELECT r.id, r.subject_asset_id, r.predicate, r.object_key, "
        "CASE WHEN o.deleted_at IS NULL THEN r.object_asset_id END AS object_asset_id "
        "FROM relationships r JOIN assets s ON s.id = r.subject_asset_id AND s.deleted_at IS NULL "
        f"LEFT JOIN assets o ON o.id = r.object_asset_id WHERE {_WHERE[direction]} "
        "AND (%(predicates)s::text[] IS NULL OR r.predicate = ANY(%(predicates)s)) "
        f"AND EXISTS (SELECT 1 FROM relationship_evidence e {_CURRENT} "
        f"WHERE e.relationship_id = r.id AND {_STATUS}) "
        "ORDER BY r.subject_asset_id, r.predicate, r.object_key LIMIT %(limit)s) "
        "SELECT p.id, p.subject_asset_id, p.predicate, p.object_key, p.object_asset_id, "
        "e.id, e.evidence_asset_id, e.evidence_revision_id, e.anchor, e.method, "
        "e.review_status, e.qualifier, e.score "
        f"FROM picked p JOIN relationship_evidence e ON e.relationship_id = p.id {_CURRENT} "
        f"WHERE {_STATUS} ORDER BY p.subject_asset_id, p.predicate, p.object_key, "
        "e.evidence_asset_id, e.evidence_revision_id, e.anchor, e.method, e.qualifier NULLS FIRST"
    )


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
) -> Edges:
    """The edges of ``asset_ids`` (``out``: they are the subject; ``in``: the resolved object)."""
    ids = _checked(asset_ids, direction, predicates, limit)
    if not ids:
        return Edges((), False)
    params = {
        "ids": ids,
        "predicates": None if predicates is None else sorted(predicates),
        "rejected": include_rejected,
        "limit": limit + 1,
    }
    cursor = await conn.execute(_query(direction), params)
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
