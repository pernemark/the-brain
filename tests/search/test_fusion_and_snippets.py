"""Fusion, the key of a tie, the choice of passages and snippets (M08-4 6, M08-32 3). Pure."""

from __future__ import annotations

from itertools import permutations
from uuid import UUID

import pytest

from brain.search.fusion_calc import (
    ItemKey,
    fused_assets,
    item_key,
    ordered,
    passage_chunks,
)
from brain.search.snippet_calc import snippet

A, B, C, D = (UUID(int=number) for number in (10, 11, 12, 13))


def by_number(asset: UUID) -> ItemKey:
    """Paths in the order of the ids, so that the examples of M08-4 read as they did."""
    return item_key(f"{asset.int:04d}", None, asset)


@pytest.mark.parametrize(
    ("keyword", "vector", "expected"),
    [
        ([A, B, A, C], [C, B], [C, B, A]),
        ([B, A], [A, B], [A, B]),  # equal scores and best ranks: the item decides
        ([A], [], [A]),
        ([], [D, C], [D, C]),
        ([C, A], [D, B], [C, D, A, B]),
        ([], [], []),
        ([A, A, A, B], [B], [B, A]),
    ],
)
def test_fusion(keyword: list[UUID], vector: list[UUID], expected: list[UUID]) -> None:
    lists = [[(asset, 0) for asset in found] for found in (keyword, vector)]
    assert fused_assets(lists, by_number) == expected


def test_an_equal_score_goes_to_the_best_rank() -> None:
    # B is tenth in one list and A eightieth in both: 1/70 == 1/140 + 1/140.
    fill = [UUID(int=number) for number in range(100, 300)]
    keyword = [*fill[:9], B, *fill[9:78], A]
    vector = [*fill[100:179], A]
    assert keyword.index(A) == vector.index(A) == 79
    lists = [[(asset, 0) for asset in found] for found in (keyword, vector)]
    order = fused_assets(lists, by_number)
    assert A < B
    assert order.index(B) < order.index(A)


# --- M08-32 criterion 3: the key of a tie -------------------------------------------------------


def test_a_tie_goes_by_the_path_then_the_title_then_the_id() -> None:
    expected = [
        item_key("Z.md", None, D),  # by code point: capitals first
        item_key("a.md", None, C),
        item_key("a.md", "", B),  # no title comes before any title, the empty one too
        item_key("a.md", "Alpha", D),
        item_key("a.md", "alpha", A),
        item_key("a.md", "alpha", B),  # both equal: the id
    ]
    for given in permutations(expected):
        assert sorted(given) == expected


def test_a_tie_of_the_fusion_goes_by_the_item_not_by_the_id() -> None:
    paths = {A: "b.md", B: "a.md"}
    lists = [[(A, 0), (B, 0)], [(B, 0), (A, 0)]]  # the ranks 1 and 2, and 2 and 1
    for given in (lists, lists[::-1]):
        assert fused_assets(given, lambda asset: item_key(paths[asset], None, asset)) == [B, A]


def test_equal_scores_of_a_list_go_by_the_item_then_the_chunk() -> None:
    paths = {A: "c.md", B: "b.md", C: "a.md", D: "d.md"}
    given = [(2.0, (D, 0)), (1.0, (A, 1)), (1.0, (B, 0)), (1.0, (A, 0)), (0.5, (C, 0))]

    def key(asset: UUID) -> ItemKey:
        return item_key(paths[asset], None, asset)

    for found in permutations(given):
        assert ordered(found, key) == [(D, 0), (B, 0), (A, 0), (A, 1), (C, 0)]


def test_scores_that_differ_a_little_are_not_a_tie() -> None:
    given = [(1.0000000000000002, (B, 0)), (1.0, (A, 0))]
    assert ordered(given, by_number) == [(B, 0), (A, 0)]


def test_passages_are_distinct_and_by_best_position() -> None:
    keyword = [(B, 0), (A, 7), (A, 3), (A, 9)]
    vector = [(A, 3), (A, 7), (A, 5), (A, 1)]
    # Best positions: 3 at 0, 7 at 1, 5 at 2, then 1 and 9 at 3 (the lower number first).
    assert passage_chunks([keyword, vector], 3) == {A: [3, 7, 5], B: [0]}
    assert passage_chunks([keyword, vector], 5) == {A: [3, 7, 5, 1, 9], B: [0]}


def test_the_snippet_of_the_work_file() -> None:
    body = "x" * 150 + " " + "Order_ID here"
    assert snippet(body, "order_id") == "x" * 99 + " Order_ID here"


@pytest.mark.parametrize(
    ("body", "text", "expected"),
    [
        ("a word", "word", "a word"),
        ("y" * 400, "absent", "y" * 300),
        ("y" * 400 + "Z", "z", "y" * 100 + "Z"),
        ("a" * 200 + "two" + "b" * 200 + "one", "one two", "a" * 100 + "two" + "b" * 197),
        ("a.b" + "c" * 200 + "a+b", "a+b", "c" * 100 + "a+b"),  # a token is no pattern
        ("İ" * 120 + "needle", "NEEDLE", "İ" * 100 + "needle"),  # lower() would be longer
        ("n" * 200 + " t32 t33", " ".join(f"t{n:02}" for n in range(1, 34)), None),
        ("", "word", ""),
    ],
)
def test_snippets(body: str, text: str, expected: str | None) -> None:
    expected = "n" * 99 + " t32 t33" if expected is None else expected
    assert snippet(body, text) == expected


def test_only_the_first_32_words_are_looked_for() -> None:
    words = " ".join(f"t{number:02}" for number in range(1, 34))
    assert snippet("n" * 400 + "t33", words) == "n" * 300
