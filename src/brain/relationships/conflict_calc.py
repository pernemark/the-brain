"""Conflicts over current evidence (pure; no I/O). Nothing is merged, dropped or overridden.

Three kinds: ``cardinality`` (a single-valued predicate with more than one distinct object for
one subject), ``qualifier`` (one relationship whose non-rejected evidence carries two or more
distinct qualifiers) and ``review`` (one relationship with confirmed and rejected evidence).
Rejected evidence counts only for ``review``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from brain.relationships.claims import Edge, EvidenceRow
from brain.relationships.vocabulary_policy import SINGLE_VALUED

KINDS = ("cardinality", "qualifier", "review")


@dataclass(frozen=True, slots=True)
class Conflict:
    """A kind and the ids of the relationships and evidence rows that disagree."""

    kind: str
    relationship_ids: tuple[UUID, ...]
    evidence_ids: tuple[UUID, ...]


def _live(edge: Edge) -> tuple[EvidenceRow, ...]:
    return tuple(row for row in edge.evidence if row.review_status != "rejected")


def _ids(rows: Sequence[EvidenceRow]) -> tuple[UUID, ...]:
    return tuple(sorted({row.id for row in rows}, key=str))


def _object_of(edge: Edge) -> str:
    if edge.object_asset_id is not None:
        return f"asset:{edge.object_asset_id}"
    return f"key:{edge.object_key}"


def _cardinality(edges: Sequence[Edge]) -> list[Conflict]:
    groups: dict[tuple[UUID, str], list[Edge]] = {}
    for edge in edges:
        if edge.predicate in SINGLE_VALUED and _live(edge):
            groups.setdefault((edge.subject_asset_id, edge.predicate), []).append(edge)
    found = []
    for members in groups.values():
        if len({_object_of(edge) for edge in members}) > 1:
            rows = [row for edge in members for row in _live(edge)]
            ids = tuple(sorted({edge.id for edge in members}, key=str))
            found.append(Conflict("cardinality", ids, _ids(rows)))
    return found


def _qualifier(edges: Sequence[Edge]) -> list[Conflict]:
    found = []
    for edge in edges:
        rows = [row for row in _live(edge) if row.qualifier is not None]
        if len({row.qualifier for row in rows}) > 1:
            found.append(Conflict("qualifier", (edge.id,), _ids(rows)))
    return found


def _review(edges: Sequence[Edge]) -> list[Conflict]:
    found = []
    for edge in edges:
        statuses = {row.review_status for row in edge.evidence}
        if {"confirmed", "rejected"} <= statuses:
            rows = [r for r in edge.evidence if r.review_status in ("confirmed", "rejected")]
            found.append(Conflict("review", (edge.id,), _ids(rows)))
    return found


def conflicts(edges: Sequence[Edge]) -> tuple[Conflict, ...]:
    """Every conflict among ``edges``, ordered by kind, then by relationship ids."""
    found = [*_cardinality(edges), *_qualifier(edges), *_review(edges)]
    found.sort(key=lambda c: (KINDS.index(c.kind), tuple(str(i) for i in c.relationship_ids)))
    return tuple(found)
