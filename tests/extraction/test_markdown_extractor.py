"""The ``markdown`` adapter (M07-3 criterion 7)."""

from __future__ import annotations

import pytest

from brain.extraction import line_blocks_calc, markdown_calc
from brain.extraction.markdown_extractor import MarkdownExtractor
from tests.extraction.adapter_support import Row, check_sections, document_of, lost, rows, texts

pytestmark = pytest.mark.anyio

MARKDOWN = "text/markdown"


async def of(source: str) -> list[Row]:
    document = await document_of(MarkdownExtractor(), source.encode(), MARKDOWN)
    check_sections(document)
    return rows(document)


async def test_atx_headings() -> None:
    source = "intro\n# One #\n## Two ##  \n### Three\n#### Four#\n##### Five\n  ###### Six\n# B\n"
    assert await of(source) == [
        ("text", "lines=1", None, None, "intro"),
        ("heading", "lines=2", 1, (1,), "One"),
        ("heading", "lines=3", 2, (1, 1), "Two"),
        ("heading", "lines=4", 3, (1, 1, 1), "Three"),
        ("heading", "lines=5", 4, (1, 1, 1, 1), "Four#"),
        ("heading", "lines=6", 5, (1, 1, 1, 1, 1), "Five"),
        ("heading", "lines=7", 6, (1, 1, 1, 1, 1, 1), "Six"),
        ("heading", "lines=8", 1, (2,), "B"),
    ]


@pytest.mark.parametrize(
    "line", ["#7", "#nospace", "####### seven", "#", "# ##", "    # code", "\t# code", "> # q",
             "- # item", "# \x0c"],
)  # fmt: skip
async def test_what_is_not_a_heading_is_text(line: str) -> None:
    assert await of(line) == [("text", "lines=1", None, None, line)]


async def test_setext_headings_take_the_whole_paragraph() -> None:
    source = "  Two\nlines  \n===\nbody\nSub\n ---  \n"
    assert await of(source) == [
        ("heading", "lines=1-3", 1, (1,), "Two\nlines"),
        ("heading", "lines=4-6", 2, (1, 1), "body\nSub"),
    ]


async def test_the_lines_before_a_setext_heading_in_its_block_stay_text() -> None:
    assert await of("***\nfoo\n---\n") == [
        ("text", "lines=1", None, None, "***"),
        ("heading", "lines=2-3", 2, (1,), "foo"),
    ]
    lines = [f"w{n}" for n in range(70)]
    assert await of("___\n" + "\n".join(lines) + "\n===\n") == [
        ("text", "lines=1", None, None, "___"),
        ("heading", "lines=2-72", 1, (1,), "\n".join(lines)),
    ]
    assert await of("    code\nfoo\n===\n") == [
        ("text", "lines=1", None, None, "    code"),
        ("heading", "lines=2-3", 1, (1,), "foo"),
    ]


async def test_a_paragraph_over_one_block_is_still_one_heading() -> None:
    lines = [f"w{n}" for n in range(130)]
    document = await document_of(
        MarkdownExtractor(), ("\n".join(lines) + "\n===\nx\n").encode(), MARKDOWN
    )
    assert rows(document) == [
        ("heading", "lines=1-131", 1, (1,), "\n".join(lines)),
        ("text", "lines=132", None, (1,), "x"),
    ]


async def test_a_paragraph_too_large_for_a_heading_stays_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(markdown_calc, "MAX_ELEMENT_CHARS", 3)
    assert await of("abcd\n===\n") == [("text", "lines=1-2", None, None, "abcd\n===")]


@pytest.mark.parametrize(
    "source",
    [
        "    code\n===",
        "- a\n---",
        "> a\n---",
        "1. a\n===",
        "a\n    ===",
        "a\n= =",
        "a\n- b\n---",
    ],
)
async def test_an_underline_without_a_paragraph_is_text(source: str) -> None:
    assert [row[0] for row in await of(source)] == ["text"]


async def test_fenced_code_holds_no_heading_and_keeps_blank_lines() -> None:
    source = (
        "# A\n```py\n# not a heading\n\n~~~\n``\n````\n\n  ~~~~\n# also not\n~~~\n~~~~~ \n# B\n"
    )
    assert await of(source) == [
        ("heading", "lines=1", 1, (1,), "A"),
        ("text", "lines=2-7", None, (1,), "```py\n# not a heading\n\n~~~\n``\n````"),
        ("text", "lines=9-12", None, (1,), "  ~~~~\n# also not\n~~~\n~~~~~ "),
        ("heading", "lines=13", 1, (2,), "B"),
    ]


async def test_an_unclosed_fence_runs_to_the_end() -> None:
    assert await of("text\n~~~\n# a\n\n# b\n") == [
        ("text", "lines=1", None, None, "text"),
        ("text", "lines=2-5", None, None, "~~~\n# a\n\n# b"),
    ]


async def test_backticks_in_the_info_string_open_no_fence() -> None:
    assert await of("```a```\n# h\n") == [
        ("text", "lines=1", None, None, "```a```"),
        ("heading", "lines=2", 1, (1,), "h"),
    ]


@pytest.mark.parametrize("closer", ["---", "..."])
async def test_front_matter_holds_no_heading(closer: str) -> None:
    source = f"---\r\ntitle: x\r\n# no\r\n{closer}\r\n# yes\r\n"
    assert await of(source) == [
        ("text", "lines=1-4", None, None, f"---\ntitle: x\n# no\n{closer}"),
        ("heading", "lines=5", 1, (1,), "yes"),
    ]


async def test_a_dash_line_after_text_without_front_matter_is_an_underline() -> None:
    assert await of("title: x\n---\n") == [("heading", "lines=1-2", 2, (1,), "title: x")]
    assert await of("---\ntitle: x\n") == [("text", "lines=1-2", None, None, "---\ntitle: x")]


async def test_keys() -> None:
    document = await document_of(MarkdownExtractor(), b"# a\nb\n", "text/x-markdown")
    assert document.keys() == ("lines=1#1", "lines=2#1")


async def test_a_bound_stops_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(line_blocks_calc, "MAX_ELEMENTS", 2)
    document = await document_of(MarkdownExtractor(), b"# a\nb\n# c\nd\ne\n===\n", MARKDOWN)
    assert texts(document) == ["a", "b"]
    assert lost(document) == [("lines=3-6", "too_large")]
