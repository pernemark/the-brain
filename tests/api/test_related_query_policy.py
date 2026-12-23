"""The parameters of ``related`` (M10-5 criterion 1, pure)."""

from __future__ import annotations

import pytest

from brain.api import related_query_policy as policy
from brain.relationships.vocabulary_policy import PREDICATES


@pytest.mark.parametrize(
    ("items", "types", "depth", "limit"),
    [
        ([], None, 1, 50),
        ([("depth", "1"), ("limit", "1")], None, 1, 1),
        ([("depth", "3"), ("limit", "200")], None, 3, 200),
        ([("types", "uses")], {"uses"}, 1, 50),
        ([("types", "uses,defines")], {"uses", "defines"}, 1, 50),
        ([("types", "uses,uses")], {"uses"}, 1, 50),
        ([("types", ",".join(sorted(PREDICATES)))], PREDICATES, 1, 50),
    ],
)
def test_accepted(
    items: list[tuple[str, str]], types: set[str] | None, depth: int, limit: int
) -> None:
    got = policy.parse(items)
    assert got.types == (None if types is None else frozenset(types))
    assert (got.depth, got.limit) == (depth, limit)


@pytest.mark.parametrize(
    "items",
    [
        [("depth", "0")],
        [("depth", "4")],
        [("depth", "01")],
        [("depth", "+1")],
        [("depth", " 1")],
        [("depth", "1\n")],
        [("depth", "\u0661")],  # Arabic-Indic one
        [("depth", "")],
        [("limit", "0")],
        [("limit", "201")],
        [("limit", "1000000000000000000000")],
        [("types", "")],
        [("types", "nope")],
        [("types", "uses,")],
        [("types", "uses, defines")],
        [("depth", "1"), ("depth", "1")],
        [("types", "uses"), ("types", "defines")],
        [("type", "uses")],
        [("Depth", "1")],
        [("", "")],
    ],
)
def test_refused_with_fixed_text(items: list[tuple[str, str]]) -> None:
    with pytest.raises(policy.InvalidQuery) as caught:
        policy.parse(items)
    assert str(caught.value) == "the query parameters are not valid"
