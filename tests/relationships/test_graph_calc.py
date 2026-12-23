"""M09-10 criterion 1: how per-asset decisions combine into shown edges (pure, hand-built values).

Synthetic values only. ``verified`` stands for what ``verify_hits`` kept in one call.
"""

from __future__ import annotations

import dataclasses
import json
from uuid import UUID, uuid4

from brain.extraction.anchors import LineAnchor
from brain.permissions.views import VisibleAsset
from brain.relationships import graph_calc
from brain.relationships.claims import Edge, EvidenceRow
from brain.relationships.related_types import RelatedEdge

HIDDEN_QUALIFIER = "QUALIFIER-HIDDEN-001"


def asset(asset_id: UUID, revision_id: UUID | None = None) -> VisibleAsset:
    return VisibleAsset(
        asset_id, uuid4(), None, f"docs/{asset_id}.md", None, None, revision_id or uuid4()
    )


def row(
    edge_id: UUID,
    evidence: VisibleAsset | None = None,
    *,
    status: str = "explicit",
    method: str = "link",
    qualifier: str | None = None,
    line: int = 1,
) -> EvidenceRow:
    asset_id = uuid4() if evidence is None else evidence.id
    revision = uuid4() if evidence is None else evidence.current_revision_id
    assert revision is not None
    score = 0.5 if method in ("embedding", "co_reference") else None
    return EvidenceRow(
        uuid4(),
        edge_id,
        asset_id,
        revision,
        LineAnchor(line, line),
        method,
        status,
        qualifier,
        score,
    )


def edge(
    subject: UUID,
    rows: list[EvidenceRow] | None = None,
    *,
    key: str = "url:example.test/a",
    obj: UUID | None = None,
    edge_id: UUID | None = None,
    predicate: str = "links_to",
) -> Edge:
    found = edge_id or uuid4()
    return Edge(found, subject, predicate, key, obj, tuple(rows or ()))


def dump(value: object) -> str:
    if isinstance(value, tuple):
        return json.dumps([dataclasses.asdict(v) for v in value], default=str, sort_keys=True)
    return json.dumps(dataclasses.asdict(value), default=str, sort_keys=True)  # type: ignore[call-overload]


class World:
    """A subject asset S, an evidence asset W and an object O, all verified by default."""

    def __init__(self) -> None:
        self.s, self.w, self.o = asset(uuid4()), asset(uuid4()), asset(uuid4())
        self.id = uuid4()

    def verified(self, *hidden: VisibleAsset) -> dict[UUID, VisibleAsset]:
        return {a.id: a for a in (self.s, self.w, self.o) if a not in hidden}

    def edge(self, *rows: EvidenceRow, key: str = "url:example.test/a", obj: bool = True) -> Edge:
        return edge(
            self.s.id,
            list(rows) or [row(self.id, self.w)],
            key=key,
            obj=self.o.id if obj else None,
            edge_id=self.id,
        )


def test_a_fully_verified_edge_is_shown_with_its_evidence() -> None:
    w = World()
    (shown,) = graph_calc.shown_edges([w.edge()], w.verified(), 1)
    assert (shown.id, shown.hop, shown.subject_asset_id, shown.object_asset_id) == (
        w.id,
        1,
        w.s.id,
        w.o.id,
    )
    (evidence,) = shown.evidence
    assert evidence.asset == w.w
    assert shown.inferred is False


def test_a_an_unverified_subject_drops_the_edge() -> None:
    w = World()
    assert graph_calc.shown_edges([w.edge()], w.verified(w.s), 1) == ()


def test_b_no_verified_evidence_asset_drops_the_edge() -> None:
    w = World()
    assert graph_calc.shown_edges([w.edge()], w.verified(w.w), 1) == ()


def test_b_mutation_the_object_alone_never_keeps_an_edge() -> None:
    """Subject and evidence unverified, object verified: nothing is shown."""
    w = World()
    assert graph_calc.shown_edges([w.edge()], w.verified(w.s, w.w), 1) == ()
    assert graph_calc.shown_edges([w.edge()], w.verified(w.w), 1) == ()


def test_c_evidence_verified_at_another_revision_is_dropped() -> None:
    w = World()
    stale = row(w.id, w.w)
    moved = dataclasses.replace(w.w, current_revision_id=uuid4())
    verified = {**w.verified(), w.w.id: moved}
    assert graph_calc.shown_edges([w.edge(stale)], verified, 1) == ()
    fresh = row(w.id, moved, line=2)
    (shown,) = graph_calc.shown_edges([w.edge(stale, fresh)], verified, 1)
    assert [e.id for e in shown.evidence] == [fresh.id]


def test_d_only_the_verified_evidence_row_is_shown() -> None:
    w = World()
    hidden = asset(uuid4())
    seen = row(w.id, w.w, qualifier="1.0")
    unseen = row(w.id, hidden, qualifier=HIDDEN_QUALIFIER, line=77)
    shown = graph_calc.shown_edges([w.edge(seen, unseen)], w.verified(), 1)
    assert [e.id for e in shown[0].evidence] == [seen.id]
    text = dump(shown)
    for secret in (HIDDEN_QUALIFIER, str(unseen.id), str(hidden.id), '"first": 77'):
        assert secret not in text


def test_e_rejected_rows_alone_drop_the_edge() -> None:
    w = World()
    rejected = row(w.id, w.w, status="rejected", method="embedding")
    assert graph_calc.shown_edges([w.edge(rejected)], w.verified(), 1) == ()
    explicit = row(w.id, w.w, line=2)
    (shown,) = graph_calc.shown_edges([w.edge(explicit, rejected)], w.verified(), 1)
    assert [(e.id, e.review_status) for e in shown.evidence] == [
        (explicit.id, "explicit"),
        (rejected.id, "rejected"),
    ]


def test_f_a_verified_object_is_kept_and_an_unverified_one_reads_unresolved() -> None:
    w = World()
    (kept,) = graph_calc.shown_edges([w.edge()], w.verified(), 1)
    assert kept.object_asset_id == w.o.id
    the_row = row(w.id, w.w)
    hidden = graph_calc.shown_edges([w.edge(the_row)], w.verified(w.o), 1)
    unresolved = graph_calc.shown_edges([w.edge(the_row, obj=False)], w.verified(w.o), 1)
    assert hidden[0].object_asset_id is None
    assert dump(hidden) == dump(unresolved)
    assert str(w.o.id) not in dump(hidden)


def test_g_an_asset_key_needs_its_verified_object() -> None:
    w = World()
    key = f"asset:{w.o.id}"
    (shown,) = graph_calc.shown_edges([w.edge(key=key)], w.verified(), 1)
    assert shown.object_asset_id == w.o.id
    assert graph_calc.shown_edges([w.edge(key=key)], w.verified(w.o), 1) == ()
    assert graph_calc.shown_edges([w.edge(key=key, obj=False)], w.verified(), 1) == ()
    other = f"asset:{uuid4()}"
    assert graph_calc.shown_edges([w.edge(key=other)], w.verified(), 1) == ()


def test_h_inferred_marks_edges_supported_only_by_inferred_evidence() -> None:
    w = World()
    candidate = row(w.id, w.w, status="candidate", method="embedding")
    confirmed = row(w.id, w.w, status="confirmed", method="co_reference", line=2)
    explicit = row(w.id, w.w, line=3)
    rejected_explicit = row(w.id, w.w, status="rejected", method="embedding", line=4)

    def inferred(*rows: EvidenceRow) -> bool:
        return graph_calc.shown_edges([w.edge(*rows)], w.verified(), 1)[0].inferred

    assert inferred(candidate) is True
    assert inferred(confirmed) is True
    assert inferred(candidate, rejected_explicit) is True
    assert inferred(candidate, explicit) is False
    assert inferred(explicit) is False


def test_i_frontier_holds_unvisited_shown_endpoints_by_id() -> None:
    a, b, c, d = sorted(uuid4() for _ in range(4))

    def shown(subject: UUID, obj: UUID | None) -> RelatedEdge:
        return RelatedEdge(uuid4(), 1, subject, "links_to", "url:example.test/x", obj, (), False)

    edges = [shown(d, c), shown(b, None), shown(a, d), shown(c, b)]
    assert graph_calc.frontier(edges, {a}) == (b, c, d)
    assert graph_calc.frontier(edges, {a, b, c, d}) == ()
    assert graph_calc.frontier([shown(d, None)], set()) == (d,)


def test_shown_edges_keep_the_input_order() -> None:
    w = World()
    first, second = World(), World()
    verified = {**first.verified(), **second.verified(), **w.verified()}
    shown = graph_calc.shown_edges([second.edge(), w.edge(), first.edge()], verified, 2)
    assert [e.id for e in shown] == [second.id, w.id, first.id]
    assert {e.hop for e in shown} == {2}


def test_conflicts_are_computed_over_shown_rows_only() -> None:
    w = World()
    seen = row(w.id, w.w, qualifier="1.0")
    hidden_row = row(w.id, asset(uuid4()), qualifier="2.0", line=2)
    shown = graph_calc.shown_edges([w.edge(seen, hidden_row)], w.verified(), 1)
    assert graph_calc.shown_conflicts(shown) == ()
    other = row(w.id, w.w, qualifier="2.0", line=3)
    shown = graph_calc.shown_edges([w.edge(seen, other)], w.verified(), 1)
    (conflict,) = graph_calc.shown_conflicts(shown)
    assert conflict.kind == "qualifier"
    assert set(conflict.evidence_ids) == {seen.id, other.id}


def test_reprs_name_no_field() -> None:
    w = World()
    (shown,) = graph_calc.shown_edges([w.edge(row(w.id, w.w, qualifier="1.0"))], w.verified(), 1)
    assert repr(shown) == "<RelatedEdge>"
    assert repr(shown.evidence[0]) == "<RelatedEvidence>"
