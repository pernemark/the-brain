"""Unquoted ``href`` values (M12-67 criterion 1). Synthetic text with reserved example hosts."""

from __future__ import annotations

import pytest

from tests.references.support import parse_text, targets


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("<a href=page.html>", "rel:page.html"),
        ("<a href = page.html >", "rel:page.html"),
        ("<a href=\n\tpage.html>", "rel:page.html"),
        ("<A HREF=page.html>", "rel:page.html"),
        ("<a class=x id=y href=page.html>", "rel:page.html"),
        ("<a href=page.html class=x>", "rel:page.html"),
        ('<a title="t" href=page.html>', "rel:page.html"),
        ("<a\nhref=page.html>", "rel:page.html"),
        ('<a class="x"\n   href=page.html\n>', "rel:page.html"),
        ('<area shape="rect" href=page.html>', "rel:page.html"),
        ("<link rel=stylesheet href=page.html>", "rel:page.html"),
        ("<a href=page.html?a=1&b=2>", "rel:page.html?a=1&b=2"),
        ("<a href=docs/>", "rel:docs/"),
        ("<a href=page.html#top>", "rel:page.html"),
        ('<a href="x.html" href=page.html>', "rel:x.html"),
    ],
)
def test_an_unquoted_value_is_a_link(text: str, expected: str) -> None:
    assert targets(text)[0] == expected


@pytest.mark.parametrize(
    "text",
    [
        "<a href=https://example.org/page>",
        "<link href = https://example.org/page >",
    ],
)
def test_an_absolute_unquoted_value_is_found_once(text: str) -> None:
    parsed = parse_text(text)
    assert [r.target for r in parsed.references] == ["url:https://example.org/page"]
    assert parsed.dropped == ()


@pytest.mark.parametrize(
    "text",
    [
        "<a href={link}>",
        "<a href={{ url }}>",
        'the code does href=url + "x"',
        "`href=url`",
        "<abbr href=x>",
        "<a-link href=x>",
        "<a:link href=x>",
        "<a> href=x",
        "<a id=y></a> then href=x",
        "<a href=>",
        "<a href= >",
        '<a href=x"y>',
        "<a href=x'y>",
        "<a href=x<y>",
        "<a href=x`y>",
        "<a title='href=x'>",
        '<a href="?next=1 href=x">',
    ],
)
def test_not_a_link(text: str) -> None:
    parsed = parse_text(text)
    assert [r.target for r in parsed.references if r.target in ("rel:x", "rel:url")] == []
    assert not any("{" in r.target or "}" in r.target for r in parsed.references)
    assert parsed.dropped == ()


@pytest.mark.parametrize("end", [".", ",", ")", "]"])
def test_an_absolute_value_is_trimmed_as_a_bare_url_is(end: str) -> None:
    assert targets(f"<a href=https://example.org/page{end}>") == ["url:https://example.org/page"]


def test_a_full_stop_after_an_absolute_value_is_no_part_of_it() -> None:
    parsed = parse_text("<a href=https://example.org/p.>")
    assert [r.target for r in parsed.references] == ["url:https://example.org/p"]
    assert parsed.dropped == ()


@pytest.mark.parametrize(
    "text",
    [
        '<a title="set href=x here">',
        '<a title="a > b" href=x>',  # a ">" before the value, quoted or not: the tag has ended
    ],
)
def test_gives_nothing(text: str) -> None:
    parsed = parse_text(text)
    assert parsed.references == ()
    assert parsed.dropped == ()


def test_a_refused_target_is_counted_as_in_the_quoted_form() -> None:
    assert parse_text("<a href=#top>").dropped == (("fragment_only", 1),)
    assert parse_text("<a href=mailto:a@example.org>").dropped == (("scheme", 1),)


def test_a_query_that_names_href_is_one_link() -> None:
    assert targets("<a href=p?href=q>") == ["rel:p?href=q"]
