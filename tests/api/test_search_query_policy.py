"""The query parameters of ``search`` (M10-3 criterion 1). Pure."""

from __future__ import annotations

import pytest

from brain.api.search_query_policy import InvalidQuery, SearchQuery, parse

SENT = 'a&b +c "d" * AND ümlaut 漢字 '

ACCEPTED = {
    "defaults": ([("query", "needle")], SearchQuery("needle", 10)),
    "least": ([("query", "needle"), ("limit", "1")], SearchQuery("needle", 1)),
    "most": ([("limit", "50"), ("query", "needle")], SearchQuery("needle", 50)),
    "as sent": ([("query", SENT)], SearchQuery(SENT, 10)),
    "longest": ([("query", "q" * 512)], SearchQuery("q" * 512, 10)),
}

REFUSED: dict[str, list[tuple[str, str]]] = {
    "no parameter": [],
    "no query": [("limit", "5")],
    "empty": [("query", "")],
    "blank": [("query", "   ")],
    "too long": [("query", "q" * 513)],
    "control": [("query", "a\x00b")],
    "new line": [("query", "a\nb")],
    **{
        f"limit {value!r}": [("query", "needle"), ("limit", value)]
        for value in ("0", "51", "100", "01", "+1", "-1", " 1", "1 ", "1.0", "\u0661", "")
    },
    "query twice": [("query", "needle"), ("query", "needle")],
    "limit twice": [("query", "needle"), ("limit", "5"), ("limit", "5")],
    **{
        name: [("query", "needle"), (name, "x")]
        for name in ("source", "sources", "filters", "offset", "Query", "")
    },
}


@pytest.mark.parametrize(("items", "expected"), ACCEPTED.values(), ids=ACCEPTED.keys())
def test_accepted(items: list[tuple[str, str]], expected: SearchQuery) -> None:
    assert parse(items) == expected


@pytest.mark.parametrize("items", REFUSED.values(), ids=REFUSED.keys())
def test_refused(items: list[tuple[str, str]]) -> None:
    with pytest.raises(InvalidQuery) as raised:
        parse(items)
    assert str(raised.value) == "the query parameters are not valid"


def test_the_query_shows_nothing_of_the_text() -> None:
    assert repr(SearchQuery("secret words", 3)) == "<SearchQuery>"
