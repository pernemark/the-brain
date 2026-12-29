"""``no_text``: which pages of a PDF get it, and what the record counts (M07-15 criteria 4 and 5).
Pure. All content is synthetic."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from brain.extraction import textless_pages_calc
from brain.extraction.anchor_calc import anchor_text
from brain.extraction.anchors import PageAnchor
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_policy import PART_FAILURE_REASONS
from brain.extraction.parts_place_calc import failure_of
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.textless_pages_calc import with_textless_pages
from tests.extraction.tika_support import read_xhtml

pytestmark = pytest.mark.anyio

PDF = "application/pdf"


def text(page: int) -> Element:
    return Element("text", PageAnchor(page, page), None, f"words of page {page}")


def lost(page: int, reason: str = "too_large") -> PartFailure:
    return PartFailure(PageAnchor(page, page), reason)


def shown(failures: Sequence[PartFailure]) -> list[str]:
    return [f"{anchor_text(f.anchor)} {f.reason}" for f in failures]


@pytest.mark.parametrize(
    ("with_text", "pages", "expected"),
    [
        ((1,), 0, []),
        ((), 1, ["page=1 no_text"]),
        ((), 5, ["page=1-5 no_text"]),
        ((1, 2, 3), 3, []),
        ((3, 4), 6, ["page=1-2 no_text", "page=5-6 no_text"]),
        ((1, 3), 3, ["page=2 no_text"]),
    ],
)
def test_pages_in_a_row_are_one_failure(
    with_text: tuple[int, ...], pages: int, expected: list[str]
) -> None:
    elements = [text(page) for page in with_text]
    assert shown(with_textless_pages(elements, (), pages, None)) == expected


def test_a_page_with_another_failure_keeps_it_and_the_order_is_by_page() -> None:
    found = with_textless_pages([text(5)], [lost(2), lost(5, "unsupported")], 6, None)
    assert shown(found) == [
        "page=1 no_text",
        "page=2 too_large",
        "page=3-4 no_text",
        "page=5 unsupported",
        "page=6 no_text",
    ]


def test_pages_from_a_cut_on_are_not_looked_at() -> None:
    found = with_textless_pages([text(2)], [lost(4)], 9, 4)
    assert shown(found) == ["page=1 no_text", "page=3 no_text", "page=4 too_large"]


def test_the_most_failures_end_with_the_rest_of_the_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(textless_pages_calc, "MAX_PART_FAILURES", 3)
    elements = [text(page) for page in (2, 4, 6, 8)]
    at_most = with_textless_pages(elements, (), 6, None)
    assert shown(at_most) == ["page=1 no_text", "page=3 no_text", "page=5 no_text"]
    over = with_textless_pages(elements, (), 10, None)
    assert shown(over) == ["page=1 no_text", "page=3 no_text", "page=5 too_large"]


def xhtml(*pages: str) -> bytes:
    body = "".join(f'<div class="page">{page}</div>' for page in pages)
    return f'<html xmlns="http://www.w3.org/1999/xhtml"><body>{body}</body></html>'.encode()


async def test_a_page_of_blanks_and_an_empty_table_gave_no_text() -> None:
    body = xhtml(
        "<p>words</p>",
        "<p> \n\t </p><p/>",
        "<table><tr><td> </td></tr></table>",
        "",
        "<p>more</p>",
    )
    document = await read_xhtml(body, PDF)
    assert shown(document.part_failures) == ["page=2-4 no_text"]


async def test_a_page_whose_block_is_too_large_keeps_that_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.extraction.tika_blocks_calc.MAX_ELEMENT_CHARS", 10)
    document = await read_xhtml(xhtml("", f"<p>{'x' * 11}</p>", ""), PDF)
    assert shown(document.part_failures) == [
        "page=1 no_text",
        "page=2 too_large",
        "page=3 no_text",
    ]


async def test_pages_after_a_cut_of_the_reader_are_not_looked_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("brain.extraction.tika_blocks_calc.MAX_ELEMENTS", 1)
    document = await read_xhtml(xhtml("<p>one</p>", "", "<p>three</p>", ""), PDF)
    assert shown(document.part_failures) == ["page=2 no_text", "page=3 too_large"]


async def test_another_layout_has_none() -> None:
    body = b'<html><body><div class="page"><p/></div><p>words</p></body></html>'
    document = await read_xhtml(body, "application/rtf")
    assert (document.layout, document.part_failures) == ("sections", ())


def test_the_record_counts_the_pages_of_the_tika_adapter_alone() -> None:
    def count(extractor: str, outcome: Document | ExtractionFailure) -> int | None:
        return ExtractionResult("0" * 64, PDF, extractor, "2", outcome).pages_without_text

    failures = (PartFailure(PageAnchor(2, 5), "no_text"), lost(6), lost(8, "no_text"))
    paged = Document("paged", (text(1),), failures)
    assert count("tika", paged) == 5
    assert count("tika", Document("paged", (text(1),))) == 0
    assert count("docling", paged) is None
    assert count("tika", Document("sections", ())) is None
    assert count("tika", ExtractionFailure("corrupt")) is None


def test_the_places_of_the_older_reasons_do_not_move() -> None:
    """Stored parts name a reason by its place (criterion 4)."""
    older = ("unreadable", "ocr_unreadable", "unsupported", "too_large")
    assert (*older, "no_text") == PART_FAILURE_REASONS
    for place, reason in enumerate(older):
        assert failure_of("paged", [], (1, 1, place)).reason == reason
