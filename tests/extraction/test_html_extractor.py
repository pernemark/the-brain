"""The ``html`` adapter (M07-3 criterion 8)."""

from __future__ import annotations

import pytest

from brain.extraction import html_blocks, html_table_calc, html_tokens_calc
from brain.extraction.html_extractor import HtmlExtractor
from tests.extraction.adapter_support import (
    Row,
    check_sections,
    document_of,
    encoded,
    lost,
    rows,
    texts,
)

pytestmark = pytest.mark.anyio

HTML = "text/html"


async def of(source: str) -> list[str]:
    return texts(await document_of(HtmlExtractor(), source.encode(), HTML))


async def full(source: str) -> list[Row]:
    document = await document_of(HtmlExtractor(), source.encode(), HTML)
    check_sections(document)
    return rows(document)


@pytest.mark.parametrize(
    "source",
    [
        "<script>CANARY</script><p>ok</p>",
        "<p>ok</p><script>CANARY",
        "<style>CANARY</style><p>ok</p>",
        "<p>ok</p><style>CANARY",
        "<head><title>CANARY</title>CANARY</head><p>ok</p>",
        "<p>ok</p><head>",
        "<p>ok</p><head><style>CANARY",
        "<p>ok</p><template><p>CANARY</p></template>",
        "<p>ok</p><template>CANARY",
        "<!-- CANARY --><p>ok</p>",
        "<p>ok</p><!-- CANARY",
        "<p>ok</p><!CANARY><?CANARY?>",
        "<p>ok</p><iframe>CANARY</iframe><noembed>CANARY</noembed><noframes>CANARY</noframes>",
        "<p>ok</p><xmp><p>CANARY</p></xmp><title>CANARY</title>",
        "<p>ok</p><noscript><p>CANARY</noscript><object>CANARY</object>",
        "<p>ok</p><svg><text>CANARY</text></svg><math><mi>CANARY</mi></math>",
        "<p>ok</p><plaintext></plaintext><p>CANARY",
        '<p>ok</p><a title="CANARY">',
        "<p>ok</p><a CANARY",
    ],
)
async def test_skipped_content_is_nowhere(source: str) -> None:
    result = await encoded(HtmlExtractor(), source.encode(), HTML)
    assert b"CANARY" not in result
    assert b'"text":"ok"' in result


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("<head><title>x</title><body><p>hi</p>", ["hi"]),
        ("<head><meta><p>hi</p>", ["hi"]),
        ("<head><template><body></template></head>x", ["x"]),
        ("<head><noscript></head>y</noscript></head>x", ["x"]),
        ("<body><head></head>x", ["x"]),
        ("<script></scriptx><p>no</p></SCRIPT ><p>yes</p>", ["yes"]),
        ('<a title="x>y">z</a>', ["z"]),
        ('<a b="x>y">z', ["z"]),
        ('<a b="x>y\n<p>w</p>', ["y", "w"]),
        ("<a b = 'x>y'>z", ["z"]),
        ("<p class=bob's>one</p>\n<p>two</p>\n<p>three</p>", ["one", "two", "three"]),
        (
            "<img alt=Bob's src=x>\n<p>hidden text</p>\n<p>don't</p><p>after</p>",
            ["hidden text", "don't", "after"],
        ),
        ('<a href=p?x="y>text</a>\n<p>say "no"</p>', ["text", 'say "no"']),
        ("<p/a='>'>ok", ["ok"]),
        ("<!-->a<p>b</p>", ["a", "b"]),
        ("<!--->a<p>b</p>", ["a", "b"]),
        ("<svg/><p>x</p>", ["x"]),
        ("<math /><p>x</p>", ["x"]),
        ("<svg><style/><script/></svg><p>x</p>", ["x"]),
        ("<svg><svg></svg>no</svg><p>x</p>", ["x"]),
        ("<object><object/>no</object>no</object><p>x</p>", ["x"]),
        ("<textarea><p>kept &amp;\r\n  as is</textarea>", ["<p>kept &\n  as is"]),
        ("a < b <3 <> c", ["a < b <3 <> c"]),
        ("a</br>b<br/>c", ["a\nb\nc"]),
        ("a<hr>b", ["a", "b"]),
    ],
)  # fmt: skip
async def test_tags_and_text(source: str, expected: list[str]) -> None:
    assert await of(source) == expected


async def test_character_references() -> None:
    assert await of("&lt;&aring;&#228;&#x41;&amp=&nbsp;") == ["<åäA&=\xa0"]
    assert await of("&#0;&#xD800;&#1114112;") == ["\ufffd\ufffd\ufffd"]
    assert await of("a" + "&#" + "1" * 5000 + "; b &#x" + "F" * 9000) == ["a\ufffd b \ufffd"]
    assert await of("&#" + "0" * 5000 + "65; &#x" + "0" * 5000 + "41 &#" + "0" * 5000 + ";") == [
        "A A \ufffd"
    ]


@pytest.mark.parametrize("reference", ["&amp;", "&#229;", "&#" + "0" * 40 + "229;", "&aring;"])
@pytest.mark.parametrize("offset", range(8))
async def test_slicing_never_cuts_a_reference(
    monkeypatch: pytest.MonkeyPatch, reference: str, offset: int
) -> None:
    expected = await of("x" * offset + reference * 5)
    monkeypatch.setattr(html_tokens_calc, "SLICE_BYTES", 7)
    assert await of("x" * offset + reference * 5) == expected


async def test_an_unterminated_skipped_element_is_a_part_failure() -> None:
    document = await document_of(HtmlExtractor(), b"<p>x</p>\n<object>\n<p>y</p>\n", HTML)
    assert texts(document) == ["x"]
    assert lost(document) == [("lines=2-3", "unreadable")]
    for name in ("template", "noscript", "svg", "math"):
        other = await document_of(HtmlExtractor(), f"<{name}>\ny".encode(), HTML)
        assert (texts(other), lost(other)) == ([], [("lines=1-2", "unreadable")])


STRUCTURE = """<!DOCTYPE html>
<html><head><title>T</title></head>
<body>
<h1>One</h1>
<p>first   paragraph
  goes &#10;on</p>
<h2>Two <b>bold</b></h2>
<ul><li>a<li>b</ul>
<p>c<p>d<div>e</div>
<pre>  x
\ty  </pre>
<h3><span>Three</span></h3>
</h3>
<h1>Four</h1>
</body></html>
"""


async def test_headings_blocks_and_lines() -> None:
    assert await full(STRUCTURE) == [
        ("heading", "lines=4", 1, (1,), "One"),
        ("text", "lines=5-6", None, (1,), "first paragraph goes on"),
        ("heading", "lines=7", 2, (1, 1), "Two bold"),
        ("text", "lines=8", None, (1, 1), "a"),
        ("text", "lines=8", None, (1, 1), "b"),
        ("text", "lines=9", None, (1, 1), "c"),
        ("text", "lines=9", None, (1, 1), "d"),
        ("text", "lines=9", None, (1, 1), "e"),
        ("text", "lines=10-11", None, (1, 1), "  x\n\ty  "),
        ("heading", "lines=12", 3, (1, 1, 1), "Three"),
        ("heading", "lines=14", 1, (2,), "Four"),
    ]


async def test_white_space_collapses_and_br_stays() -> None:
    assert await of("<p>  a \n\t <b> b </b> <br>  c </p>") == ["a b\nc"]
    assert await of("a<b>b</b>c") == ["abc"]


TABLE = """<table>
<caption>cap</caption>
<tr><th>a</th><th>b <table><tr><td>n1</td><td>n2</td></tr></table></th></tr>
<tr></tr>
<tr><td><p>c</p><h1>d</h1></td><td></td>
</tr>
</table>
<table><tr><td> </td></tr></table>
<p>after</p>
"""


async def test_a_table_has_rows() -> None:
    document = await document_of(HtmlExtractor(), TABLE.encode(), HTML)
    assert [row[:2] for row in rows(document)] == [
        ("text", "lines=2"),
        ("table", "lines=3-5"),
        ("text", "lines=9"),
    ]
    assert document.elements[1].rows == (("a", "b n1 n2"), ("c d", ""))
    assert document.elements[1].text == ""
    assert document.keys() == ("lines=2#1", "lines=3-5#1", "lines=9#1")


async def test_an_unclosed_table_is_kept() -> None:
    document = await document_of(HtmlExtractor(), b"<table><td>a<td>b", HTML)
    assert [element.rows for element in document.elements] == [(("a", "b"),)]


async def test_over_the_element_and_cell_bounds_nothing_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(html_blocks, "MAX_ELEMENT_CHARS", 4)
    monkeypatch.setattr(html_table_calc, "MAX_TABLE_CELLS", 2)
    assert await of("<p>abc<b>def</b></p>") == ["abc", "def"]
    document = await document_of(HtmlExtractor(), b"<table><tr><td>a<td>b<td>c</table>", HTML)
    assert [element.rows for element in document.elements] == [(("a", "b"),), (("c",),)]
    cell = await document_of(HtmlExtractor(), b"<table><td>abc<b>def</b></table>", HTML)
    assert [element.rows for element in cell.elements] == [(("abc", "def"),)]


async def test_the_tag_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(html_blocks, "MAX_TAGS", 4)
    document = await document_of(HtmlExtractor(), b"<p>a</p>\n<p>b</p>\n<p>c</p>\nd\n", HTML)
    assert texts(document) == ["a", "b"]
    assert lost(document) == [("lines=3-4", "too_large")]


async def test_the_depth_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(html_blocks, "MAX_DEPTH", 2)
    source = "<div><div><h1>x</h1><table><td>y</table></div>z</div><h1>w</h1>"
    assert await full(source) == [
        ("text", "lines=1", None, None, "xy"),
        ("text", "lines=1", None, None, "z"),
        ("heading", "lines=1", 1, (1,), "w"),
    ]


async def test_very_deep_nesting_is_a_document() -> None:
    assert await of("<div>" * 10_000 + "deep") == ["deep"]


async def test_stray_end_tags_are_boundaries() -> None:
    assert await of("a</p>b</div>c</h1>d</span>e") == ["a", "b", "c", "de"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("a </ no close\nmore text\n", ["a </ no close more text"]),
        ("x </ y\n<p>kept</p>", ["x </ y", "kept"]),
        ("a</3>b</>c</", ["a</3>b</>c</"]),
    ],
)
async def test_a_slash_without_a_letter_after_it_is_data(source: str, expected: list[str]) -> None:
    assert await of(source) == expected


async def test_breaks_and_spaces_at_the_ends_of_a_block_are_trimmed() -> None:
    assert await of("<br> <br>\n x <br> y <br> <br>") == ["x\ny"]
    assert await of("<br> " * 50 + "<pre> z </pre>") == [" z "]


@pytest.mark.parametrize(
    "name",
    ["script-loader", "style-guide", "title-bar", "svg-icon", "object-fit", "head-nav",
     "textarea.x", "template_1", "plaintext:a"],
)  # fmt: skip
async def test_only_an_exact_name_is_skipped(name: str) -> None:
    for source in (f"<{name}>kept</{name}><p>after</p>", f"<{name}>kept<p>after</p>"):
        document = await document_of(HtmlExtractor(), source.encode(), HTML)
        assert (texts(document)[-1], lost(document)) == ("after", [])
        assert "kept" in texts(document)[0]


@pytest.mark.parametrize(
    "name", ["script", "style", "title", "xmp", "iframe", "noembed", "noframes"]
)
async def test_a_raw_text_element_without_an_end_tag_is_a_part_failure(name: str) -> None:
    for head in ("", "<head>"):
        source = f"<p>x</p>\n{head}<{name}\n>\ny\nz\n"
        document = await document_of(HtmlExtractor(), source.encode(), HTML)
        assert lost(document) == [("lines=2-5", "unreadable")]
        assert texts(document) == ["x"]
    empty = await document_of(HtmlExtractor(), f"<{name}>".encode(), HTML)
    assert lost(empty) == [("lines=1", "unreadable")]
    closed = await document_of(HtmlExtractor(), f"<{name}>y</{name}>".encode(), HTML)
    assert lost(closed) == []


async def test_textarea_and_plaintext_without_an_end_tag_are_no_part_failure() -> None:
    for name in ("textarea", "plaintext"):
        document = await document_of(HtmlExtractor(), f"<{name}>y".encode(), HTML)
        assert lost(document) == []


async def test_one_part_failure_from_the_outermost_unterminated_element() -> None:
    document = await document_of(HtmlExtractor(), b"<template>\n<script>\ny", HTML)
    assert lost(document) == [("lines=1-3", "unreadable")]
