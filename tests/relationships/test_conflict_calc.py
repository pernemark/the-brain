"""M09-2 criterion 9: conflicts are computed over edges (pure) and the store keeps every row."""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.extraction.anchors import LineAnchor
from brain.relationships import store, store_reads
from brain.relationships.claims import Edge, EvidenceRow
from brain.relationships.conflict_calc import Conflict, conflicts
from tests.relationships.support import AConn, claim, new_doc

SUBJECT = uuid4()


def ev(status: str = "explicit", qualifier: str | None = None) -> EvidenceRow:
    method = "link" if status == "explicit" else "embedding"
    score = None if status == "explicit" else 0.5
    return EvidenceRow(
        uuid4(), uuid4(), uuid4(), uuid4(), LineAnchor(1, 1), method, status, qualifier, score
    )


def edge(
    predicate: str = "depends_on",
    key: str = "maven:g:a",
    obj: UUID | None = None,
    *rows: EvidenceRow,
    subject: UUID = SUBJECT,
) -> Edge:
    return Edge(uuid4(), subject, predicate, key, obj, rows or (ev(),))


def kinds(found: tuple[Conflict, ...]) -> list[str]:
    return [c.kind for c in found]


def test_no_edges_no_conflicts() -> None:
    assert conflicts([]) == ()


def test_a_single_valued_predicate_with_two_objects() -> None:
    a, b = edge("has_parent", "url:a"), edge("has_parent", "url:b")
    (found,) = conflicts([a, b])
    assert found.kind == "cardinality"
    assert set(found.relationship_ids) == {a.id, b.id}
    assert set(found.evidence_ids) == {a.evidence[0].id, b.evidence[0].id}


def test_cardinality_counts_resolved_assets_before_keys() -> None:
    target = uuid4()
    same = [edge("has_parent", "url:a", target), edge("has_parent", "url:b", target)]
    assert conflicts(same) == ()
    mixed = [edge("has_parent", "url:a"), edge("has_parent", "url:b", target)]
    assert kinds(conflicts(mixed)) == ["cardinality"]
    one_key = [edge("has_parent", "url:a"), edge("has_parent", "url:a")]
    assert conflicts(one_key) == ()


def test_cardinality_is_per_subject_and_ignores_multi_valued_predicates() -> None:
    other = uuid4()
    assert (
        conflicts([edge("has_parent", "url:a"), edge("has_parent", "url:b", subject=other)]) == ()
    )
    many = [edge("links_to", f"url:{n}") for n in range(5)]
    many += [edge("depends_on", f"maven:g:{n}") for n in range(5)]
    assert conflicts(many) == ()


def test_a_single_valued_edge_with_only_rejected_evidence_does_not_count() -> None:
    one = edge("has_parent", "url:a")
    rejected = edge("has_parent", "url:b", None, ev("rejected"))
    assert conflicts([one, rejected]) == ()


def test_two_versions_of_one_dependency() -> None:
    e = edge("depends_on", "maven:g:a", None, ev(qualifier="1.2"), ev(qualifier="1.3"))
    (found,) = conflicts([e])
    assert found.kind == "qualifier"
    assert found.relationship_ids == (e.id,)
    assert len(found.evidence_ids) == 2


def test_qualifier_rules() -> None:
    assert (
        conflicts([edge("depends_on", "maven:g:a", None, ev(qualifier="1.2"), ev(qualifier="1.2"))])
        == ()
    )
    assert conflicts([edge("depends_on", "maven:g:a", None, ev(qualifier="1.2"), ev())]) == ()
    assert conflicts([edge("depends_on", "maven:g:a", None, ev(qualifier="1.2"))]) == ()
    rejected = edge("depends_on", "maven:g:a", None, ev(qualifier="1.2"), ev("rejected", "1.3"))
    assert conflicts([rejected]) == ()


def test_rejected_and_confirmed_on_one_edge() -> None:
    e = edge("related_to", "asset:x", None, ev("confirmed"), ev("rejected"))
    (found,) = conflicts([e])
    assert found.kind == "review"
    assert len(found.evidence_ids) == 2
    assert conflicts([edge("related_to", "asset:x", None, ev("rejected"), ev("candidate"))]) == ()
    assert conflicts([edge("related_to", "asset:x", None, ev("confirmed"), ev("candidate"))]) == ()


def test_a_rejected_qualifier_with_confirmed_evidence_is_only_a_review_conflict() -> None:
    e = edge("depends_on", "maven:g:a", None, ev("confirmed", "1.2"), ev("rejected", "1.3"))
    assert kinds(conflicts([e])) == ["review"]


def test_order_is_deterministic() -> None:
    a = edge("has_parent", "url:a")
    b = edge("has_parent", "url:b")
    q = edge("depends_on", "maven:g:a", None, ev(qualifier="1"), ev(qualifier="2"))
    r = edge("related_to", "asset:x", None, ev("confirmed"), ev("rejected"))
    forward = conflicts([r, q, a, b])
    assert kinds(forward) == ["cardinality", "qualifier", "review"]
    assert forward == conflicts([b, a, q, r])


@pytest.mark.anyio
async def test_the_store_keeps_every_conflicting_row(aconn: AConn, source_id: UUID) -> None:
    child, one, two = [await new_doc(aconn, source_id) for _ in range(3)]
    await store.record(
        aconn,
        one.ref,
        frozenset({"maven_pom"}),
        [
            claim(
                child.asset_id,
                "maven:g:p1",
                predicate="has_parent",
                method="maven_pom",
                qualifier="1.0",
            ),
        ],
    )
    await store.record(
        aconn,
        two.ref,
        frozenset({"maven_pom"}),
        [
            claim(
                child.asset_id,
                "maven:g:p2",
                predicate="has_parent",
                method="maven_pom",
                qualifier="1.0",
            ),
        ],
    )
    read = await store_reads.edges(aconn, [child.asset_id], direction="out")
    assert len(read.edges) == 2
    assert kinds(conflicts(read.edges)) == ["cardinality"]
    await store.record(
        aconn,
        one.ref,
        frozenset({"maven_pom"}),
        [
            claim(
                child.asset_id,
                "maven:g:p1",
                predicate="has_parent",
                method="maven_pom",
                qualifier="1.0",
            ),
            claim(
                child.asset_id,
                "maven:g:p1",
                predicate="has_parent",
                method="maven_pom",
                qualifier="2.0",
                line=2,
            ),
        ],
    )
    again = await store_reads.edges(aconn, [child.asset_id], direction="out")
    assert sum(len(e.evidence) for e in again.edges) == 3
    assert kinds(conflicts(again.edges)) == ["cardinality", "qualifier"]
