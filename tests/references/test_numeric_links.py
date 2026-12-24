"""Numeric character references in links and bare URLs (M12-67 criterion 2). Synthetic text."""

from __future__ import annotations

import pytest

from tests.references.support import parse_text, targets

ABSOLUTE = {
    "markdown": "[x](https://example.org/p?a=1{}b=2)",
    "definition": "[x]: https://example.org/p?a=1{}b=2",
    "autolink": "<https://example.org/p?a=1{}b=2>",
    "quoted": '<a href="https://example.org/p?a=1{}b=2">',
    "unquoted": "<a href=https://example.org/p?a=1{}b=2>",
    "bare": "see https://example.org/p?a=1{}b=2 there",
}
RELATIVE = {
    "markdown": "[x](p?a=1{}b=2)",
    "definition": "[x]: p?a=1{}b=2",
    "quoted": '<a href="p?a=1{}b=2">',
    "unquoted": "<a href=p?a=1{}b=2>",
}
WHOLE = "p?a=1&b=2"
CUT = "p?a=1"
FORTY = "&#" + "0" * 38 + "38;"
CASES = [
    ("&#38;", WHOLE),
    ("&#x26;", WHOLE),
    ("&#X26;", WHOLE),
    ("&#38", WHOLE),
    ("&#35;", CUT),
    ("&#32;", CUT),
    ("&#34;", CUT),
    ("&#62;", CUT),
    ("&#96;", CUT),
    ("&#9;", CUT),
    ("&#1;", CUT),
    (FORTY, "p?a=1&"),  # longer than the bound: as written, and cut at its "#"
]


@pytest.mark.parametrize("form", sorted(ABSOLUTE))
@pytest.mark.parametrize(("reference", "rest"), CASES)
def test_in_an_absolute_url(form: str, reference: str, rest: str) -> None:
    assert targets(ABSOLUTE[form].format(reference)) == [f"url:https://example.org/{rest}"]


@pytest.mark.parametrize("form", sorted(RELATIVE))
@pytest.mark.parametrize(("reference", "rest"), CASES)
def test_in_a_relative_link(form: str, reference: str, rest: str) -> None:
    # A quoted value that holds white space or a quote is no link, as before.
    refused = form == "quoted" and reference in ("&#32;", "&#34;", "&#62;", "&#96;", "&#9;", "&#1;")
    assert targets(RELATIVE[form].format(reference)) == ([] if refused else [f"rel:{rest}"])


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("[x](a&#38;#35;b)", "rel:a&"),  # decoded once: the "#" of the second is a fragment
        ("[x](a&#38;#38;b)", "rel:a&"),
        ("[x](a&amp;b)", "rel:a&amp;b"),
        ("[x](a&#38;amp;b)", "rel:a&amp;b"),
        ("[x](a&#38;)", "rel:a&"),
        ("https://example.org/a&#47;b)c", "url:https://example.org/a/b"),
    ],
)
def test_decoded_once_and_then_cut(text: str, expected: str) -> None:
    assert targets(text) == [expected]


def test_other_text_is_not_decoded() -> None:
    keys = frozenset({"ABC"})
    assert targets("&#91;&#91;Title&#93;&#93; ABC&#45;1 `a&#47;b.py`", keys) == []


def test_references_keep_the_order_of_the_text() -> None:
    text = "[x](a&#38;b) [[One]] [y](c&#38;d) [[Two]] https://example.org/&#101; end [[Three]]"
    assert targets(text) == [
        "rel:a&b",
        "wiki:One",
        "rel:c&d",
        "wiki:Two",
        "url:https://example.org/e",
        "wiki:Three",
    ]


@pytest.mark.parametrize(
    "value",
    ['xmlns="', 'targetNamespace="', 'a:schemaLocation="'],
)
def test_a_reference_in_a_namespace_value_makes_no_link(value: str) -> None:
    parsed = parse_text(f'{value}https://example.org/a&#32;b" [x](y&#38;z)')
    assert [r.target for r in parsed.references] == ["rel:y&z"]
