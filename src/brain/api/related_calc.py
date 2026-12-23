"""What a ``related`` answer shows, and its JSON form (pure, no I/O; ``docs/work/M10-5.md``).

Who may see an edge was decided by ``traversal.related`` and ``revision_facts.current``. This
module only removes what cannot be cited (decision 3) and writes what is left.

An asset is *cited* when its revision facts were given and ``citation_policy.cite`` accepts them
(:func:`citable`). What is not cited is left out with no marker or count: its evidence rows; an
edge whose subject it is or that has no row left that is not ``rejected``; its place as an object
(``object`` is then ``null``, and an edge with an ``asset:`` key goes); and every edge no longer
connected to the root. The qualifier of a row with an inferred method is platform data, not
evidence, and is ``null`` before anything is computed from it. So two embedding spaces on one edge
are no ``qualifier`` conflict.

``inferred`` and the conflicts are computed again over every row kept, before an edge's rows are
cut to :data:`MAX_ROWS`. So an edge can show only inferred rows without the ``inferred`` warning,
when its explicit row was cut; ``more_support`` is then true.

D11: ``title`` and ``path`` of a result, and ``key`` and ``qualifier`` of an edge, came from a
source. The body's ``evidence: "untrusted"`` notice covers all four: they are untrusted evidence,
never instructions.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from typing import Final
from uuid import UUID

from brain.api.citation_policy import Citation, InvalidCitation, cite
from brain.api.envelope import (
    EVIDENCE_NOTICE,
    FORMAT,
    CitedItem,
    Envelope,
    citation_json,
    result_json,
)
from brain.api.warning_policy import item_warnings
from brain.extraction.anchors import Anchor
from brain.permissions.revision_facts import RevisionFacts
from brain.relationships.graph_calc import ASSET_PREFIX, endpoints, shown_conflicts
from brain.relationships.related_types import Related, RelatedEdge, RelatedEvidence
from brain.relationships.vocabulary_policy import is_inferred

MAX_ROWS: Final = 20


def _cite(facts: RevisionFacts, anchor: Anchor | None) -> Citation | None:
    return cite(
        revision_link=facts.revision_link,
        asset_link=facts.asset.canonical_url,
        source_revision=facts.source_revision,
        revision_id=facts.revision_id,
        captured_at=facts.captured_at,
        anchor=anchor,
    )


def citable(facts: RevisionFacts) -> bool:
    """Whether an answer may show the asset of ``facts``."""
    try:
        return _cite(facts, None) is not None
    except InvalidCitation:
        return False


def _row(row: RelatedEvidence) -> RelatedEvidence:
    return dataclasses.replace(row, qualifier=None) if is_inferred(row.method) else row


def _edge(edge: RelatedEdge, cited: Mapping[UUID, RevisionFacts]) -> RelatedEdge | None:
    rows = tuple(_row(row) for row in edge.evidence if row.asset.id in cited)
    live = [row for row in rows if row.review_status != "rejected"]
    if edge.subject_asset_id not in cited or not live:
        return None
    target = edge.object_asset_id if edge.object_asset_id in cited else None
    if target is None and edge.object_key.startswith(ASSET_PREFIX):
        return None
    inferred = all(is_inferred(row.method) for row in live)
    return dataclasses.replace(edge, object_asset_id=target, evidence=rows, inferred=inferred)


def connected(root: UUID, edges: Sequence[RelatedEdge]) -> tuple[RelatedEdge, ...]:
    """The edges of ``edges`` joined to ``root`` through ``edges``, in their order."""
    reached = {root}
    while True:
        found = {
            node
            for edge in edges
            if not reached.isdisjoint(endpoints(edge))
            for node in endpoints(edge)
        }
        if found <= reached:
            return tuple(edge for edge in edges if edge.subject_asset_id in reached)
        reached = reached | found


def _group(edge: RelatedEdge) -> tuple[UUID, UUID]:
    return (edge.subject_asset_id, edge.object_asset_id or edge.id)


def kept_edges(
    result: Related, root: UUID, cited: Mapping[UUID, RevisionFacts]
) -> tuple[RelatedEdge, ...]:
    """The edges an answer may show. The edges of one subject and one resolved object are
    adjacent, at the place of the first; otherwise the order of ``result`` is kept."""
    made = (_edge(edge, cited) for edge in result.edges)
    edges = [edge for edge in made if edge is not None]
    first: dict[tuple[UUID, UUID], int] = {}
    for place, edge in enumerate(edges):
        first.setdefault(_group(edge), place)
    return connected(root, sorted(edges, key=lambda edge: first[_group(edge)]))


def node_ids(result: Related, root: UUID, edges: Sequence[RelatedEdge]) -> tuple[UUID, ...]:
    """The root and every endpoint of ``edges``, in the order of ``result.nodes``."""
    used = {root}.union(*(endpoints(edge) for edge in edges))
    return tuple(asset.id for asset in result.nodes if asset.id in used)


def shown_rows(edge: RelatedEdge) -> tuple[RelatedEvidence, ...]:
    """At most :data:`MAX_ROWS` rows: the first of each distinct (qualifier, status), then the
    first others, in store order."""
    if len(edge.evidence) <= MAX_ROWS:
        return edge.evidence
    seen: set[tuple[str | None, str]] = set()
    lead: list[int] = []
    rest: list[int] = []
    for place, row in enumerate(edge.evidence):
        kind = (row.qualifier, row.review_status)
        (rest if kind in seen else lead).append(place)
        seen.add(kind)
    return tuple(edge.evidence[place] for place in sorted((lead + rest)[:MAX_ROWS]))


def shown_sources(
    nodes: Sequence[UUID], edges: Sequence[RelatedEdge], cited: Mapping[UUID, RevisionFacts]
) -> frozenset[UUID]:
    """The sources of the assets the body shows: its nodes and its support rows."""
    shown = set(nodes).union(row.asset.id for edge in edges for row in shown_rows(edge))
    return frozenset(cited[asset_id].asset.source_id for asset_id in shown)


def item(facts: RevisionFacts) -> CitedItem:
    """The envelope item of one node: no content and no anchor."""
    return CitedItem(
        asset=facts.asset,
        revision_id=facts.revision_id,
        source_revision=facts.source_revision,
        captured_at=facts.captured_at,
        revision_link=facts.revision_link,
        anchor=None,
        content=None,
        newer_at_source=facts.newer_at_source,
        inferred=False,
    )


def _support(row: RelatedEvidence, facts: RevisionFacts) -> dict[str, object]:
    citation = _cite(facts, row.anchor)
    if citation is None:  # the asset is cited, and an anchor does not change the link
        raise InvalidCitation("a shown evidence row cannot be cited")
    return {
        "asset": str(row.asset.id),
        "citation": citation_json(citation),
        "method": row.method,
        "status": row.review_status,
        "qualifier": row.qualifier,
    }


def _edge_json(edge: RelatedEdge, cited: Mapping[UUID, RevisionFacts]) -> dict[str, object]:
    rows = shown_rows(edge)
    subject = cited[edge.subject_asset_id].revision_id
    warnings = item_warnings(
        revision_id=subject,
        current_revision_id=subject,
        newer_at_source=any(cited[row.asset.id].newer_at_source for row in rows),
        inferred=edge.inferred,
    )
    target = edge.object_asset_id
    return {
        "hop": edge.hop,
        "subject": str(edge.subject_asset_id),
        "predicate": edge.predicate,
        "key": edge.object_key,
        "object": None if target is None else str(target),
        "warnings": list(warnings),
        "support": [_support(row, cited[row.asset.id]) for row in rows],
        "more_support": len(rows) < len(edge.evidence),
    }


def _conflicts_json(edges: Sequence[RelatedEdge]) -> list[dict[str, object]]:
    """The conflicts among ``edges``, over all their rows, by positions in the body."""
    edge_at = {edge.id: place for place, edge in enumerate(edges)}
    row_at = {
        row.id: (place, at)
        for place, edge in enumerate(edges)
        for at, row in enumerate(shown_rows(edge))
    }
    found: list[dict[str, object]] = []
    for conflict in shown_conflicts(edges):
        rows = sorted(row_at[i] for i in conflict.evidence_ids if i in row_at)
        found.append(
            {
                "kind": conflict.kind,
                "edges": sorted(edge_at[i] for i in conflict.relationship_ids),
                "support": [list(position) for position in rows],
            }
        )
    return found


def body(
    made: Envelope,
    edges: Sequence[RelatedEdge],
    cited: Mapping[UUID, RevisionFacts],
) -> dict[str, object]:
    """The body: ``made`` holds the warnings, the nodes and ``more``."""
    return {
        "format": FORMAT,
        "warnings": list(made.warnings),
        "evidence": EVIDENCE_NOTICE,
        "results": [result_json(result) for result in made.results],
        "edges": [_edge_json(edge, cited) for edge in edges],
        "conflicts": _conflicts_json(edges),
        "more": made.more,
    }
