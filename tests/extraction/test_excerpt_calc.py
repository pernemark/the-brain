"""The text at an anchor and the check of a quote (M07-7 criteria 2, 5 and 6), on documents made
here. Synthetic words only."""

from __future__ import annotations

import random
from typing import Any

import pytest

from brain.extraction import (
    Anchor,
    Document,
    Element,
    Excerpt,
    LineAnchor,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    excerpt_at,
    stands_at,
)
from brain.extraction.excerpt_calc import piece_of
from brain.extraction.text_calc import element_text, split_text
from tests.extraction.support import sample_documents

WHOLE = 1_000_000


def text(anchor: Anchor, words: str) -> Element:
    section = anchor if type(anchor) is SectionAnchor and anchor.path != (0,) else None
    return Element("text", anchor, section, words)


def sheet(name: str, cells: tuple[int, int, int, int], word: str) -> Element:
    return Element("sheet", SheetAnchor(name, *cells), None, "", rows=((word, "n"),))


def at(document: Document, anchor: Anchor) -> Excerpt:
    found = excerpt_at(document, anchor, limit=WHOLE)
    assert found is not None
    return found


PAGES = Document(
    "paged",
    (
        text(PageAnchor(1, 1), "  one \n"),
        text(PageAnchor(2, 3), "over two"),
        text(PageAnchor(4, 4), "four"),
    ),
)


@pytest.mark.parametrize("page", [2, 3])
def test_an_element_over_pages_is_found_from_each_and_gives_its_own_anchor(page: int) -> None:
    found = at(PAGES, PageAnchor(page, page))

    assert (found.text, found.anchor, found.next) == ("over two", PageAnchor(2, 3), None)


def test_elements_are_joined_in_order_and_nothing_is_trimmed() -> None:
    found = at(PAGES, PageAnchor(1, 2))

    assert found.text == "  one \n\n\nover two"
    assert found.anchor == PageAnchor(1, 3)


def test_the_anchor_covered_can_be_narrower_than_the_one_asked_for() -> None:
    assert at(PAGES, PageAnchor(3, 90)).anchor == PageAnchor(2, 4)
    assert at(PAGES, PageAnchor(4, 90)).anchor == PageAnchor(4, 4)


def test_lines_are_found_by_overlap() -> None:
    document = Document("lines", (text(LineAnchor(2, 4), "a"), text(LineAnchor(6, 6), "b")))

    assert at(document, LineAnchor(4, 5)).anchor == LineAnchor(2, 4)
    assert excerpt_at(document, LineAnchor(5, 5), limit=WHOLE) is None


def test_a_slide_is_given_without_its_notes() -> None:
    document = Document(
        "slides",
        (
            text(SlideAnchor(1, False), "shown"),
            Element("notes", SlideAnchor(1, True), None, "said"),
            text(SlideAnchor(2, False), "next"),
        ),
    )

    assert at(document, SlideAnchor(1, False)).text == "shown"
    notes = at(document, SlideAnchor(1, True))
    assert (notes.text, notes.anchor) == ("said", SlideAnchor(1, True))
    assert not stands_at(document, SlideAnchor(1, False), "said")
    assert excerpt_at(document, SlideAnchor(3, False), limit=WHOLE) is None


SECTIONS = Document(
    "sections",
    (
        text(SectionAnchor((0,)), "preamble"),
        Element("heading", SectionAnchor((1,)), SectionAnchor((1,)), "One", level=1),
        text(SectionAnchor((1, 1)), "inner"),
        text(SectionAnchor((1, 2)), "more"),
        text(SectionAnchor((2,)), "two"),
    ),
    (PartFailure(SectionAnchor((3,)), "unreadable"),),
)


def test_a_section_holds_the_sections_below_it() -> None:
    found = at(SECTIONS, SectionAnchor((1,)))

    assert found.text == "One\n\ninner\n\nmore"
    assert found.anchor == SectionAnchor((1,))
    assert at(SECTIONS, SectionAnchor((1, 2))).text == "more"
    assert at(SECTIONS, SectionAnchor((0,))).text == "preamble"


CELLS = Document(
    "sheets",
    (
        sheet("Data", (1, 1, 2, 2), "top"),
        sheet("Data", (5, 4, 6, 5), "low"),
        sheet("Other", (1, 1, 2, 2), "elsewhere"),
    ),
    (PartFailure(SheetAnchor("Lost", 3, 2, 9, 4), "too_large"),),
)


def test_a_sheet_range_gives_the_overlapping_tables_of_that_sheet_whole() -> None:
    found = at(CELLS, SheetAnchor("Data", 2, 2, 5, 4))

    assert found.text == "top\tn\n\nlow\tn"
    assert found.anchor == SheetAnchor("Data", 1, 1, 6, 5)
    assert at(CELLS, SheetAnchor("Data", 6, 5, 6, 5)).anchor == SheetAnchor("Data", 5, 4, 6, 5)
    # Rows and columns must both overlap.
    assert excerpt_at(CELLS, SheetAnchor("Data", 1, 4, 2, 5), limit=WHOLE) is None
    assert excerpt_at(CELLS, SheetAnchor("Data", 5, 1, 6, 2), limit=WHOLE) is None


@pytest.mark.parametrize(
    ("document", "anchor"),
    [
        (PAGES, LineAnchor(1, 1)),
        (PAGES, SlideAnchor(1, False)),
        (SECTIONS, PageAnchor(1, 1)),
        (PAGES, PageAnchor(5, 9)),
        (SECTIONS, SectionAnchor((4,))),
        (SECTIONS, SectionAnchor((1, 3))),
        (CELLS, SheetAnchor("data", 1, 1, 9, 9)),
    ],
)
def test_where_nothing_stands_and_nothing_is_missing_there_is_no_excerpt(
    document: Document, anchor: Anchor
) -> None:
    assert excerpt_at(document, anchor, limit=WHOLE) is None
    assert not stands_at(document, anchor, "one")


UNREAD_PAGES = Document(
    "paged",
    (text(PageAnchor(1, 1), "one"),),
    (PartFailure(PageAnchor(3, 3), "unreadable"), PartFailure(PageAnchor(5, 6), "too_large")),
)


@pytest.mark.parametrize(
    ("document", "asked", "covered"),
    [
        (UNREAD_PAGES, PageAnchor(2, 5), PageAnchor(3, 6)),
        (CELLS, SheetAnchor("Lost", 1, 1, 4, 9), SheetAnchor("Lost", 3, 2, 9, 4)),
        (SECTIONS, SectionAnchor((3,)), SectionAnchor((3,))),
    ],
    ids=["page", "sheet", "section"],
)
def test_a_part_that_was_not_read_is_no_empty_place(
    document: Document, asked: Anchor, covered: Anchor
) -> None:
    found = at(document, asked)

    assert (found.text, found.anchor, found.next) == ("", covered, None)
    assert found.failures
    assert set(found.failures) <= set(document.part_failures)


def test_failures_beside_elements_are_given_and_do_not_widen_the_anchor() -> None:
    found = at(UNREAD_PAGES, PageAnchor(1, 3))

    assert (found.text, found.anchor) == ("one", PageAnchor(1, 1))
    assert found.failures == (UNREAD_PAGES.part_failures[0],)


@pytest.mark.parametrize(
    ("quote", "stands"),
    [
        ("over two", True),
        ("one \n\n\nover", True),
        ("Over two", False),
        ("one over", False),
        ("four", False),
        ("", False),
        (" \n", False),
    ],
)
def test_a_quote_stands_only_character_for_character(quote: str, stands: bool) -> None:
    assert stands_at(PAGES, PageAnchor(1, 3), quote) is stands


def _words(chance: random.Random) -> str:
    alphabet = "ab cd\n\t \U0001f600é"
    made = "".join(chance.choice(alphabet) for _ in range(chance.randint(1, 60)))
    return made if made.strip() else made + "x"


def test_pieces_join_back_to_the_whole_text() -> None:
    chance = random.Random(7)
    for _ in range(400):
        elements = tuple(
            text(PageAnchor(n, n), _words(chance)) for n in range(1, chance.randint(2, 6))
        )
        document = Document("paged", elements)
        anchor = PageAnchor(1, 9)
        whole = at(document, anchor)
        limit = chance.randint(1, 40)
        pieces, start = [], 0
        for _turn in range(len(whole.text) + 1):
            piece = excerpt_at(document, anchor, start=start, limit=limit)
            assert piece is not None
            assert 0 < len(piece.text) <= limit
            assert piece.anchor == whole.anchor
            pieces.append(piece.text)
            if piece.next is None:
                break
            assert piece.next == start + len(piece.text)
            start = piece.next
        else:
            pytest.fail("the pieces do not end")
        assert "".join(pieces) == whole.text
        assert excerpt_at(document, anchor, start=len(whole.text), limit=limit) is None
        assert excerpt_at(document, anchor, start=len(whole.text) + 5, limit=limit) is None


def test_a_piece_ends_at_whitespace() -> None:
    found = excerpt_at(PAGES, PageAnchor(2, 2), limit=7)

    assert found is not None
    assert (found.text, found.next) == ("over ", 5)


@pytest.mark.parametrize(
    "bad",
    [{"start": -1}, {"start": 1.0}, {"start": True}, {"limit": 0}, {"limit": True}, {"limit": "9"}],
)
def test_a_start_or_limit_out_of_range_is_refused(bad: dict[str, Any]) -> None:
    given: dict[str, Any] = {"start": 0, "limit": 10, **bad}

    with pytest.raises(ValueError, match=r"^start must be"):
        excerpt_at(PAGES, PageAnchor(1, 1), **given)


# --- the whole document (M10-4 decision 4) --------------------------------------------------------


@pytest.mark.parametrize("layout", list(sample_documents()))
def test_without_an_anchor_the_whole_document_is_given(layout: str) -> None:
    document = sample_documents()[layout]

    found = excerpt_at(document, None, limit=WHOLE)

    assert found is not None
    assert found.text == "\n\n".join(element_text(element) for element in document.elements)
    assert (found.anchor, found.next) == (None, None)
    assert found.failures == document.part_failures
    pieces, start = [], 0
    while True:
        piece = excerpt_at(document, None, start=start, limit=3)
        assert piece is not None
        assert len(piece.text) <= 3
        assert (piece.anchor, piece.failures) == (None, document.part_failures)
        pieces.append(piece.text)
        if piece.next is None:
            break
        start = piece.next
    assert "".join(pieces) == found.text
    end = max(1, len(found.text))
    assert excerpt_at(document, None, start=end, limit=3) is None


def test_the_pieces_are_those_of_the_index() -> None:
    chosen = random.Random(1)
    text = "".join(chosen.choice(["ab", " ", "\n", "\U0001f333", "\r\n"]) for _ in range(400))
    for limit in (1, 2, 7, 399, len(text) - 1, len(text), len(text) + 1):
        made, start = [], 0
        while (piece := piece_of(text, start, limit)) is not None:
            made.append(piece[0])
            if piece[1] is None:
                break
            start = piece[1]
        assert made == list(split_text(text, limit))
    assert piece_of("", 0, 1) == ("", None)
    assert piece_of("", 1, 1) is None
