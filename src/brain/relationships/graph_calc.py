"""How per-asset decisions combine into shown edges (pure; no I/O). ``docs/work/M09-10.md`` D-b to
D-e and D-i.

``verified`` maps each asset id that ``verify_hits`` kept in this ``related`` call to its
``VisibleAsset``; an id that is absent was not verified, whatever the reason. Nothing here decides
whether one asset is visible: it only applies that set.

- An evidence row is shown when its asset is verified at exactly the row's revision.
- An edge is shown when its subject is verified and at least one shown row is not ``rejected``.
  Its rejected shown rows stay, with their status (a ``review`` conflict stays visible, D10).
- A resolved object that is verified stays. One that is not reads as unresolved, identical to an
  edge that never resolved. An ``asset:`` key names its object itself, so such an edge is shown
  only when the key names exactly the resolved object and that object is verified.
- Conflicts are computed on ``claims.Edge`` values rebuilt from shown edges and their shown rows
  only (:func:`shown_conflicts`), so no count or id of anything hidden reaches them.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from uuid import UUID

from brain.permissions.views import VisibleAsset
from brain.relationships.claims import Edge, EvidenceRow
from brain.relationships.conflict_calc import Conflict, conflicts
from brain.relationships.related_types import RelatedEdge, RelatedEvidence
from brain.relationships.vocabulary_policy import INFERRED_METHODS

ASSET_PREFIX = "asset:"


def _shown_rows(edge: Edge, verified: Mapping[UUID, VisibleAsset]) -> tuple[RelatedEvidence, ...]:
    shown = []
    for row in edge.evidence:
        asset = verified.get(row.evidence_asset_id)
        if asset is None or asset.current_revision_id != row.evidence_revision_id:
            continue
        shown.append(
            RelatedEvidence(
                row.id, asset, row.anchor, row.method, row.review_status, row.qualifier, row.score
            )
        )
    return tuple(shown)


def _object(edge: Edge, verified: Mapping[UUID, VisibleAsset]) -> tuple[bool, UUID | None]:
    """Whether the edge may be shown, and the object id it shows."""
    target = edge.object_asset_id
    seen = target is not None and target in verified
    if edge.object_key.startswith(ASSET_PREFIX):
        named = seen and edge.object_key == f"{ASSET_PREFIX}{target}"
        return named, target if named else None
    return True, target if seen else None


def _edge(edge: Edge, verified: Mapping[UUID, VisibleAsset], hop: int) -> RelatedEdge | None:
    if edge.subject_asset_id not in verified:
        return None
    rows = _shown_rows(edge, verified)
    live = [row for row in rows if row.review_status != "rejected"]
    if not live:
        return None
    keep, target = _object(edge, verified)
    if not keep:
        return None
    inferred = all(row.method in INFERRED_METHODS for row in live)
    return RelatedEdge(
        edge.id,
        hop,
        edge.subject_asset_id,
        edge.predicate,
        edge.object_key,
        target,
        rows,
        inferred,
    )


def shown_edges(
    edges: Sequence[Edge], verified: Mapping[UUID, VisibleAsset], hop: int
) -> tuple[RelatedEdge, ...]:
    """The edges of ``edges`` the run may see, in input order, each with its shown rows only."""
    found = (_edge(edge, verified, hop) for edge in edges)
    return tuple(edge for edge in found if edge is not None)


def endpoints(edge: RelatedEdge) -> tuple[UUID, ...]:
    """The shown endpoints of one shown edge: its subject and its object when shown."""
    if edge.object_asset_id is None:
        return (edge.subject_asset_id,)
    return (edge.subject_asset_id, edge.object_asset_id)


def frontier(shown: Sequence[RelatedEdge], visited: Set[UUID]) -> tuple[UUID, ...]:
    """The endpoints of ``shown`` not in ``visited``, each once, ordered by id (D-h)."""
    return tuple(sorted({node for edge in shown for node in endpoints(edge)} - visited))


def shown_conflicts(shown: Sequence[RelatedEdge]) -> tuple[Conflict, ...]:
    """``conflict_calc.conflicts`` over ``claims.Edge`` values rebuilt from ``shown`` only."""
    rebuilt = [
        Edge(
            edge.id,
            edge.subject_asset_id,
            edge.predicate,
            edge.object_key,
            edge.object_asset_id,
            tuple(
                EvidenceRow(
                    row.id,
                    edge.id,
                    row.asset.id,
                    _revision(row),
                    row.anchor,
                    row.method,
                    row.review_status,
                    row.qualifier,
                    row.score,
                )
                for row in edge.evidence
            ),
        )
        for edge in shown
    ]
    return conflicts(rebuilt)


def _revision(row: RelatedEvidence) -> UUID:
    revision = row.asset.current_revision_id
    if revision is None:  # a shown row was verified at its revision; never None
        raise ValueError("a shown evidence row has no revision")
    return revision
