"""M09-8 criterion 2: the ``rel:`` rewrite and the character references of raw HTML."""

import pytest

from brain.relationships.link_targets import decode_numeric, target_key
from tests.references.support import parse_text

PAGE = "org/repo/docs/a.md"
WEB = "https://example.org/a/"


def key(target: str, *, base: str | None = None, from_html: bool = False) -> str | None:
    return target_key(target, from_html=from_html, location=PAGE, base=base)


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("rel:../b.md", "loc:org/repo/b.md"),
        ("rel:../../../x", "loc:x"),
        ("rel:../../../../x", "rel:../../../../x"),
        ("rel:b%20c.md", "loc:org/repo/docs/b%20c.md"),
        ("rel:/x", "rel:/x"),
        ("path:src/x.py", "path:src/x.py"),
        ("url:https://example.org/", "url:https://example.org/"),
    ],
)
def test_the_rewrite_outside_the_web(target: str, expected: str) -> None:
    assert key(target) == expected


@pytest.mark.parametrize(
    ("target", "base", "expected"),
    [
        ("rel:other.html", "https://example.org/docs/", "url:https://example.org/docs/other.html"),
        ("rel:other.html", "https://example.org/docs", "url:https://example.org/other.html"),
        ("rel:/x", WEB, "url:https://example.org/x"),
        ("rel:../../x", WEB, "url:https://example.org/x"),
    ],
)
def test_web_relative_links_join_the_page_url(target: str, base: str, expected: str) -> None:
    assert key(target, base=base) == expected


def test_a_join_over_the_key_bound_stays_relative() -> None:
    target = "rel:" + "x" * 2040
    assert key(target, base=WEB) == target


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("rel:p?a=1&amp;b=2", "url:https://example.org/a/p?a=1&b=2"),
        ("url:https://example.org/p?a=1&amp;b=2", "url:https://example.org/p?a=1&b=2"),
        ("rel:a&num;top", "url:https://example.org/a/a"),
        ("rel:http&colon;//example.net/x", "url:http://example.net/x"),
    ],
)
def test_raw_html_targets_are_decoded(target: str, expected: str) -> None:
    assert key(target, base=WEB, from_html=True) == expected


@pytest.mark.parametrize(
    "target",
    [
        "rel:a&NewLine;b",
        "rel:a&Tab;b",
        "rel:&nbsp;",
        "rel:&num;top",
        "rel:javascript&colon;x",
        "rel:&sol;&sol;example.net/x",
        "url:https://example.org/a&NewLine;b",
    ],
)
@pytest.mark.parametrize("base", [None, WEB])
def test_a_decoded_target_that_is_no_key_is_dropped(target: str, base: str | None) -> None:
    assert key(target, base=base, from_html=True) is None


def test_only_raw_html_is_decoded() -> None:
    assert key("rel:a&amp;b") == "loc:org/repo/docs/a&amp;b"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('<a href="p?a=1&#38;b=2">', '<a href="p?a=1&amp;b=2">'),
        ("<a href='p&#x26b'>", "<a href='p\u026b'>"),
        ("<a href='p&#x26;b'>", "<a href='p&amp;b'>"),
        ('<a href="a&#47;b&#35;c">', '<a href="a/b#c">'),
        ('<a href="a&#10;b&#34;c&#9;d">', '<a href="a b c d">'),
        ("see https://example.org/?a&#38 end", "see https://example.org/?a&amp end"),
        ("&#91;&#91;Title&#93;&#93; and A&#38;B", "&#91;&#91;Title&#93;&#93; and A&#38;B"),
        ('<a href="&#' + "1" * 5000 + ';">', '<a href="&#' + "1" * 5000 + ';">'),
    ],
)
def test_numeric_references_are_decoded_in_links_only(text: str, expected: str) -> None:
    out = decode_numeric(text)
    assert out == expected
    assert out.count("\n") == text.count("\n")
    assert len(out) <= len(text)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<a href=p?a=1&#38;b=2>", "<a href=p?a=1&amp;b=2>"),
        ("<a href=p?a&#38;amp;b>", "<a href=p?a&amp;amp;b>"),
        ("<a href=a&#35;b>", "<a href=a#b>"),
        ("<a href=a&#32;b>", "<a href=a b>"),
        ("<p>A&#38;B href=a&#38;b", "<p>A&#38;B href=a&#38;b"),
        ("<a href={a&#38;b}>", "<a href={a&#38;b}>"),
    ],
)
def test_unquoted_values_are_prepared_like_quoted_ones(text: str, expected: str) -> None:
    assert decode_numeric(text) == expected


@pytest.mark.parametrize(
    "text",
    ["<a href=p?a&#38;amp;b>", '<a href="p?a&#38;amp;b">'],
)
def test_nothing_is_decoded_twice(text: str) -> None:
    (reference,) = parse_text(decode_numeric(text)).references
    assert key(reference.target, from_html=True) == "loc:org/repo/docs/p?a&amp;b"
