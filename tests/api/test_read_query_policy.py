"""The query parameters of ``read`` (M10-4 criterion 1), pure."""

from __future__ import annotations

import pytest

from brain.api.read_query_policy import DEFAULT_LIMIT, MAX_LIMIT, InvalidQuery, parse
from brain.core.text_policy import MAX_STORED_KEY_BYTES
from brain.extraction.anchor_calc import MAX_ANCHOR_TEXT
from brain.extraction.anchors import LineAnchor, SheetAnchor

Pairs = list[tuple[str, str]]

GOOD: list[tuple[Pairs, tuple[object, ...]]] = [
    ([], (None, None, 0, 20_000)),
    ([("limit", "1")], (None, None, 0, 1)),
    ([("limit", "100000")], (None, None, 0, 100_000)),
    ([("start", "0")], (None, None, 0, 20_000)),
    ([("revision", "v 1"), ("start", "1")], ("v 1", None, 1, 20_000)),
    ([("revision", "v"), ("start", "9" * 18)], ("v", None, 10**18 - 1, 20_000)),
    ([("revision", "x" * MAX_STORED_KEY_BYTES)], ("x" * MAX_STORED_KEY_BYTES, None, 0, 20_000)),
    ([("range", "lines=2-3")], (None, LineAnchor(2, 3), 0, 20_000)),
    ([("range", "sheet=a%20b!A1:B2")], (None, SheetAnchor("a b", 1, 1, 2, 2), 0, 20_000)),
]

BAD: list[Pairs] = [
    *([("limit", value)] for value in ("0", "100001", "01", "+1", "", " 1", "1 ", "-1", "1.0")),
    [("limit", "\u0661")],
    [("limit", "9" * 5000)],
    *(
        [("revision", "v"), ("start", value)]
        for value in ("-1", "00", "01", "", "\u0661", "1" * 19)
    ),
    [("start", "1")],
    [("start", "1"), ("range", "lines=1")],
    *([("revision", value)] for value in ("", " ", "\u2003", "a\x00", "\ud800")),
    [("revision", "x" * (MAX_STORED_KEY_BYTES + 1))],
    [("revision", "\u00e5" * MAX_STORED_KEY_BYTES)],
    *(
        [("range", value)]
        for value in ("", " ", "lines=3-2", "Lines=1", "page=01", "lines=1-1", "lines=0", "x")
    ),
    [("range", "section=" + "1" * MAX_ANCHOR_TEXT)],
    *(
        [(name, value), (name, value)]
        for name, value in (
            ("revision", "v"),
            ("range", "page=1"),
            ("start", "0"),
            ("limit", "1"),
            ("form", "extracted"),
        )
    ),
    [("anchor", "page=1")],
    [("Limit", "1")],
    *([("form", value)] for value in ("", "source", "Extracted", " extracted", "extracted ")),
    [("Form", "extracted")],
    [("", "")],
]


@pytest.mark.parametrize(("items", "expected"), GOOD)
def test_what_is_accepted(items: Pairs, expected: tuple[object, ...]) -> None:
    query = parse(items)
    assert (query.revision, query.anchor, query.start, query.limit) == expected
    assert repr(query) == "<ReadQuery>"


@pytest.mark.parametrize("items", BAD)
def test_what_is_refused_with_a_fixed_text(items: Pairs) -> None:
    with pytest.raises(InvalidQuery) as caught:
        parse(items)
    assert str(caught.value) == "the query parameters are not valid"


def test_the_bounds() -> None:
    assert (DEFAULT_LIMIT, MAX_LIMIT) == (20_000, 100_000)


@pytest.mark.parametrize(("items", "expected"), GOOD)
def test_the_form_is_accepted_beside_every_other_parameter(
    items: Pairs, expected: tuple[object, ...]
) -> None:
    plain, asked = parse(items), parse([*items, ("form", "extracted")])
    assert (plain.extracted, asked.extracted) == (False, True)
    assert (asked.revision, asked.anchor, asked.start, asked.limit) == expected
