"""What a ``related`` answer keeps and how it is cut (M10-5 decisions 3, 4, 7 and 8, pure).

Synthetic values only.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from brain.api import cited_calc, envelope
from brain.api import related_calc as calc
from brain.extraction.anchors import LineAnchor
from brain.permissions.revision_facts import RevisionFacts
from brain.permissions.views import VisibleAsset
from brain.relationships.related_types import Related, RelatedEdge, RelatedEvidence

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def uid(n: int) -> UUID:
    return UUID(int=n, version=4)


def asset(n: int, link: str | None = "https://example.test/a") -> VisibleAsset:
    return VisibleAsset(uid(n), uid(900), None, f"docs/{n}.md", None, link, uid(1000 + n))


def facts(n: int, *, link: str | None = "https://example.test/a", label: str = "r1") -> (
    RevisionFacts
):  # fmt: skip
    return RevisionFacts(asset(n, link), uid(1000 + n), label, WHEN, None, False)


def row(
    n: int,
    of: int = 1,
    method: str = "link",
    status: str = "explicit",
    qualifier: str | None = None,
) -> RelatedEvidence:
    return RelatedEvidence(
        uid(5000 + n), asset(of), LineAnchor(n, n), method, status, qualifier, None
    )


def edge(
    n: int,
    subject: int,
    target: int | None,
    *rows: RelatedEvidence,
    key: str | None = None,
    hop: int = 1,
) -> RelatedEdge:
    return RelatedEdge(
        uid(3000 + n),
        hop,
        uid(subject),
        "links_to",
        key or f"url:https://example.test/{n}",
        None if target is None else uid(target),
        rows or (row(n, subject),),
        False,
    )


def related(*edges: RelatedEdge, nodes: tuple[int, ...] = (1, 2, 3, 4, 5)) -> Related:
    assets = tuple(asset(n) for n in nodes)
    return Related(assets[0], assets, edges, (), False, None)


def cited(*numbers: int) -> dict[UUID, RevisionFacts]:
    return {uid(n): facts(n) for n in numbers}


def numbers(edges: tuple[RelatedEdge, ...]) -> list[int]:
    return [e.id.int & 0xFFFF for e in edges]


def kept(result: Related, *citable: int) -> tuple[RelatedEdge, ...]:
    return calc.kept_edges(result, uid(1), cited(*citable))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (facts(1), True),
        (facts(1, link=None), False),
        (facts(1, link="not a link"), False),
        (facts(1, label=" "), False),
    ],
)
def test_citable(value: RevisionFacts, expected: bool) -> None:
    assert cited_calc.citable(value) is expected


def test_an_uncited_asset_leaves_no_trace() -> None:
    by_two = edge(1, 1, 3, row(1, 2), row(2, 1))
    only_two = edge(2, 1, 3, row(3, 2))
    rejected_left = edge(3, 1, 3, row(4, 2), row(5, 1, "embedding", "rejected"))
    subject_two = edge(4, 2, 1, row(6, 1))
    object_two = edge(5, 1, 2)
    named_two = edge(6, 1, 2, key=f"asset:{uid(2)}")
    got = kept(related(by_two, only_two, rejected_left, subject_two, object_two, named_two), 1, 3)
    assert numbers(got) == [3001, 3005]
    assert [r.asset.id for r in got[0].evidence] == [uid(1)]
    assert got[1].object_asset_id is None


def test_an_edge_no_longer_joined_to_the_root_goes() -> None:
    result = related(edge(1, 1, 2), edge(2, 2, 3, hop=2), edge(3, 3, 4, hop=3), edge(4, 1, 5))
    assert numbers(kept(result, 1, 3, 4, 5)) == [3001, 3004]
    assert numbers(kept(result, 1, 2, 3, 4, 5)) == [3001, 3002, 3003, 3004]
    # The first edge goes with its evidence: the two behind it hang on nothing.
    cut = related(edge(1, 1, 2, row(1, 5)), edge(2, 2, 3, hop=2), edge(3, 3, 4, hop=3))
    assert kept(cut, 1, 2, 3, 4) == ()


def test_connection_runs_against_the_direction_of_an_edge_and_in_any_order() -> None:
    edges = (edge(1, 3, 2), edge(2, 4, None), edge(3, 2, 1))
    assert numbers(calc.connected(uid(1), edges)) == [3001, 3003]


def test_edges_of_one_pair_are_adjacent_at_the_place_of_the_first() -> None:
    pairs: tuple[tuple[int, int | None], ...] = ((1, 2), (2, 3), (3, None), (4, 2), (5, None))
    result = related(*(edge(n, 1, target) for n, target in pairs))
    assert numbers(kept(result, 1, 2, 3)) == [3001, 3004, 3002, 3003, 3005]


def test_inferred_is_computed_over_what_is_kept() -> None:
    both = edge(1, 1, 2, row(1, 3), row(2, 1, "embedding", "candidate"))
    assert kept(related(both), 1, 2, 3)[0].inferred is False
    assert kept(related(both), 1, 2)[0].inferred is True


def test_an_inferred_qualifier_is_gone_before_anything_is_computed() -> None:
    spaces = edge(
        1,
        1,
        2,
        row(1, 1, "embedding", "candidate", "emb1-a"),
        row(2, 1, "embedding", "candidate", "emb1-b"),
    )
    got = kept(related(spaces), 1, 2)
    assert [r.qualifier for r in got[0].evidence] == [None, None]
    made = calc.body(_made(), got, cited(1, 2))
    assert made["conflicts"] == []


def _made() -> envelope.Envelope:
    return envelope.Envelope((), (), False)


def test_rows_are_cut_to_twenty_keeping_each_kind() -> None:
    rows = [row(n, qualifier="a") for n in range(1, 41)]
    rows += [row(n, qualifier=f"q{n}") for n in range(41, 46)]
    shown = calc.shown_rows(edge(1, 1, 2, *rows))
    assert len(shown) == calc.MAX_ROWS == 20
    assert {r.qualifier for r in shown} == {"a", "q41", "q42", "q43", "q44", "q45"}
    assert [r.id for r in shown] == sorted(r.id for r in shown)
    twenty = edge(1, 1, 2, *rows[:20])
    assert calc.shown_rows(twenty) == twenty.evidence


def test_more_kinds_than_rows_shows_the_first_of_the_first_twenty() -> None:
    rows = [row(n, qualifier=f"q{n}") for n in range(1, 26)]
    assert calc.shown_rows(edge(1, 1, 2, *rows)) == tuple(rows[:20])


def test_nodes_keep_their_order_and_sources_are_those_shown() -> None:
    result = related(edge(1, 1, 3), edge(2, 1, 2))
    assert calc.node_ids(result, uid(1), result.edges[:1]) == (uid(1), uid(3))
    assert calc.node_ids(result, uid(1), ()) == (uid(1),)
    other = RevisionFacts(
        VisibleAsset(uid(4), uid(901), None, "d", None, "https://example.test/d", uid(1004)),
        uid(1004), "r1", WHEN, None, False,
    )  # fmt: skip
    rows = [row(n) for n in range(1, 21)]
    late = row(21, 4)
    both = edge(3, 1, None, *rows, late)
    got = calc.shown_sources((uid(1),), (both,), {uid(1): facts(1), uid(4): other})
    assert got == frozenset({uid(900)})
    early = edge(3, 1, None, late, *rows)
    got = calc.shown_sources((uid(1),), (early,), {uid(1): facts(1), uid(4): other})
    assert got == frozenset({uid(900), uid(901)})


@pytest.mark.parametrize(
    "name", ["cited_calc", "related_calc", "related_query_policy", "related_route"]
)
def test_the_new_modules_never_name_the_cache_bound_or_log(name: str) -> None:
    path = Path(__file__).resolve().parents[2] / "src" / "brain" / "api" / f"{name}.py"
    text = path.read_text()
    names = set()
    for node in ast.walk(ast.parse(text)):
        for attribute in ("id", "attr", "name", "arg"):
            value = getattr(node, attribute, None)
            if isinstance(value, str):
                names.add(value)
    assert "fresh_until" not in text
    assert names.isdisjoint({"fresh_until", "logging", "getLogger", "print"})
    assert len(text.splitlines()) < 300
