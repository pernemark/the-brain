"""Slides without text and the figures of charts (M07-19 criteria 1, 4, 5 and 6): the pure rule,
the real Docling child and recorded Tika answers. All content is synthetic (``slide_inputs``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.extraction import (
    Document,
    Element,
    ExtractionResult,
    PageAnchor,
    PartFailure,
    SlideAnchor,
    anchor_text,
    tika_blocks_calc,
)
from brain.extraction import docling_wire as wire
from brain.extraction import textless_slides_calc as calc
from brain.extraction.docling_blocks_calc import Block, Lost, bounded
from brain.extraction.docling_slides import textless_slides
from brain.extraction.tika_xhtml import document_of, parse_xhtml
from tests.extraction import slide_inputs as inputs
from tests.extraction.test_docling_extractor import document_of as extracted
from tests.extraction.test_docling_extractor import stubbed

pytestmark = pytest.mark.anyio

PPT = "application/vnd.ms-powerpoint"
ODP = "application/vnd.oasis.opendocument.presentation"
RECORDED = Path(__file__).parent / "fixtures" / "tika"


def lost(document: Document) -> list[tuple[str, str]]:
    return [(anchor_text(f.anchor), f.reason) for f in document.part_failures]


def tables(document: Document) -> list[tuple[str, tuple[tuple[str, ...], ...]]]:
    return [(anchor_text(e.anchor), e.rows) for e in document.elements if e.rows is not None]


def figures(series: str = inputs.SERIES) -> tuple[tuple[str, ...], ...]:
    (spring, summer), (first, second) = inputs.SEASONS, inputs.LITRES
    return (("", series), (spring, str(first)), (summer, str(second)))


# --- criterion 6: the rule ------------------------------------------------------------------------


def text(number: int, words: str = "words", *, notes: bool = False) -> Element:
    kind = "notes" if notes else "text"
    return Element(kind, SlideAnchor(number, notes), None, words)


def failed(number: int, reason: str = "no_text", *, notes: bool = False) -> PartFailure:
    return PartFailure(SlideAnchor(number, notes), reason)


def rule(
    elements: list[Element], slides: int, failures: list[PartFailure] | None = None, cut: Any = None
) -> list[tuple[str, str]]:
    filled = calc.slides_with_text(elements)
    found = calc.with_textless_slides(filled, failures or [], slides, cut)
    return [(anchor_text(f.anchor), f.reason) for f in found]


def test_no_slide_and_all_slides() -> None:
    assert rule([], 0) == []
    assert rule([], 2) == [("slide=1", "no_text"), ("slide=2", "no_text")]
    assert rule([text(1), text(2)], 2) == []


def test_the_first_and_the_last() -> None:
    assert rule([text(2)], 3) == [("slide=1", "no_text"), ("slide=3", "no_text")]


def test_a_slide_with_only_blanks_has_no_text() -> None:
    """A blank block is no element (``bounded``), from either adapter."""
    empty = Block("table", "slide=1", None, None, "", (("", ""),))
    blocks, lost_parts, cut = bounded([empty, Block("heading", "slide=2", None, 1, "  \n ")])
    assert textless_slides(blocks, lost_parts, 2, cut) == [
        Lost("slide=1", "no_text"),
        Lost("slide=2", "no_text"),
    ]


def test_notes_alone_are_not_the_slides_text() -> None:
    assert rule([text(1, notes=True)], 1) == [("slide=1", "no_text")]


def test_a_slide_with_a_failure_of_its_own_gets_no_second_one() -> None:
    assert rule([], 3, [failed(2, "unsupported")]) == [
        ("slide=1", "no_text"),
        ("slide=2", "unsupported"),
        ("slide=3", "no_text"),
    ]
    assert rule([], 1, [failed(1, "too_large", notes=True)]) == [
        ("slide=1/notes", "too_large"),
        ("slide=1", "no_text"),
    ]


def test_slides_from_a_cut_on_are_not_looked_at() -> None:
    assert rule([text(2)], 9, [failed(4, "too_large")], cut=4) == [
        ("slide=1", "no_text"),
        ("slide=3", "no_text"),
        ("slide=4", "too_large"),
    ]


def test_the_last_place_of_the_most_failures_is_for_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(calc, "MAX_PART_FAILURES", 3)
    assert rule([], 3) == [(f"slide={n}", "no_text") for n in (1, 2, 3)]
    assert rule([], 9) == [("slide=1", "no_text"), ("slide=2", "no_text"), ("slide=3", "too_large")]


def test_who_counts_slides_and_which_failures() -> None:
    deck = Document(
        "slides",
        (),
        (failed(1), failed(2), failed(3, "unsupported"), failed(4, notes=True)),
    )

    def counted(extractor: str, document: Document) -> int | None:
        return ExtractionResult("0" * 64, wire.PPTX, extractor, "1", document).pages_without_text

    assert counted("docling", deck) == 2
    assert counted("tika", deck) == 2
    assert counted("fake", deck) is None
    assert counted("docling", Document("slides", ())) == 0
    paged = Document("paged", (), (PartFailure(PageAnchor(1, 3), "no_text"),))
    assert (counted("tika", paged), counted("docling", paged)) == (3, None)


# --- criterion 1: the deck of the work file, through the real child -------------------------------


async def test_the_deck_of_the_work_file() -> None:
    document = await extracted(inputs.table_deck(), wire.PPTX)
    assert document.layout == "slides"
    # Slide 4, a title beside a picture, is the known limit (decision 4): nothing is said of it.
    assert lost(document) == [(f"slide={n}", "no_text") for n in (1, 3, 5, 7, 8)]
    assert [(anchor_text(e.anchor), e.text) for e in document.elements if e.rows is None] == [
        ("slide=2", "Cellar stock"),
        ("slide=4", "Orchard map"),
        ("slide=5/notes", "Mention the ladder."),
    ]
    assert tables(document) == [("slide=2", figures()), ("slide=6", figures())]
    assert [e.kind for e in document.elements[:2]] == ["heading", "table"]


# --- criterion 5: charts --------------------------------------------------------------------------


async def test_a_title_two_series_and_a_chart_of_the_office_2016_kind() -> None:
    content = inputs.chart_deck(
        lambda slide: inputs.chart(
            slide, series=(("Perry", (1, 2)), ("Cider", (3, 4))), title="Pressed in the barn"
        ),
        inputs.waterfall,
    )
    document = await extracted(content, wire.PPTX)
    assert lost(document) == []
    assert [(anchor_text(e.anchor), e.kind, e.text) for e in document.elements] == [
        ("slide=1", "text", "Pressed in the barn"),
        ("slide=1", "table", ""),
        ("slide=2", "table", ""),
    ]
    assert tables(document) == [
        ("slide=1", (("", "Perry", "Cider"), ("Spring", "1", "3"), ("Summer", "2", "4"))),
        ("slide=2", figures()),
    ]


async def test_a_chart_without_data_is_unsupported_and_a_malformed_one_leaves_no_text() -> None:
    content = inputs.chart_deck(
        lambda slide: inputs.without_data(inputs.chart(slide)),
        lambda slide: inputs.malformed(inputs.chart(slide)),
        inputs.chart,
    )
    document = await extracted(content, wire.PPTX)
    assert lost(document) == [("slide=1", "unsupported"), ("slide=2", "no_text")]
    assert tables(document) == [("slide=3", figures())]


@pytest.mark.parametrize(("last", "cut"), [((49_998,), False), ((49_998, 49_999), True)])
async def test_a_chart_over_doclings_bound_of_cells_is_named(
    last: tuple[int, ...], cut: bool
) -> None:
    """One series: Docling keeps 49 999 rows and a header, 100 000 cells. A chart that fits
    exactly has a table of the same size as one that was cut, and no failure. The chart after it
    is whole."""

    def long(slide: Any) -> None:
        inputs.points_at(inputs.chart(slide), last)

    document = await extracted(inputs.chart_deck(long, inputs.chart), wire.PPTX)
    assert [(anchor, len(rows)) for anchor, rows in tables(document)] == [
        ("slide=1", 50_000),
        ("slide=2", 3),
    ]
    assert lost(document) == ([("slide=1", "too_large")] if cut else [])


async def test_a_chart_over_the_bound_of_a_table_is_too_large(tmp_path: Path) -> None:
    body = "from brain.extraction import docling_slides\ndocling_slides.MAX_TABLE_CELLS = 5"
    outcome = await stubbed(tmp_path, body).extract(_request(inputs.chart_deck(inputs.chart)))
    assert isinstance(outcome, Document)
    assert (tables(outcome), lost(outcome)) == ([], [("slide=1", "too_large")])


async def test_a_cut_deck_names_no_slide_past_the_cut(tmp_path: Path) -> None:
    content = inputs.chart_deck(lambda slide: None, inputs.chart, inputs.chart, lambda slide: None)
    body = "blocks.MAX_ELEMENTS = 1"
    outcome = await stubbed(tmp_path, body).extract(_request(content))
    assert isinstance(outcome, Document)
    assert lost(outcome) == [("slide=1", "no_text"), ("slide=3", "too_large")]


def _request(content: bytes) -> Any:
    from brain.extraction import ExtractionRequest

    return ExtractionRequest(content, wire.PPTX)


# --- criterion 4: Tika ----------------------------------------------------------------------------


async def tika(body: str, essence: str = PPT) -> Document:
    return await document_of(await parse_xhtml(body.encode(), essence))


async def test_an_empty_slide_of_a_ppt_is_named() -> None:
    recorded = (RECORDED / "ppt.xhtml").read_text(encoding="utf-8")
    words = "<p>Title of slide 2</p>\n<p>Body of slide 2</p>\n"
    assert words in recorded
    document = await tika(recorded.replace(words, ""))
    assert document.layout == "slides"
    assert lost(document) == [("slide=2", "no_text")]
    assert lost(await tika(recorded)) == []


async def test_an_odp_marks_no_slide_and_is_as_before() -> None:
    document = await tika((RECORDED / "odp.xhtml").read_text(encoding="utf-8"), ODP)
    assert (document.layout, lost(document)) == ("sections", [])


async def test_a_cut_ppt_names_no_slide_past_the_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    slide = '<div class="slide"><div class="slide-content">{}</div></div>'
    deck = "".join(slide.format(words) for words in ("", "<p>a</p>", "<p>b</p>", ""))
    monkeypatch.setattr(tika_blocks_calc, "MAX_ELEMENTS", 1)
    document = await tika(f"<html><body>{deck}</body></html>")
    assert lost(document) == [("slide=1", "no_text"), ("slide=3", "too_large")]
