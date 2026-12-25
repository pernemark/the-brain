"""M07-13 criterion 8, the two bounds of a place that no size of a document here reaches: what is
kept of a great many matching elements, and the text parts of one piece. Pure; synthetic numbers."""

from __future__ import annotations

from brain.extraction import parts_calc
from brain.extraction.anchors import PageAnchor
from brain.extraction.parts_place_calc import Place, slices_of

# The entries of a paged document: first page, last page, offset of the text, its length.


def test_only_the_elements_of_the_piece_are_kept() -> None:
    place = Place(PageAnchor(1, 1), start=1000, limit=100, most_failures=0)
    # Every second of 200,000 elements of one character: none of them is a neighbour of another.
    place.add_elements("paged", [], ((1, 1, 6 * n, 1) for n in range(100_000)))
    assert place.matched == 100_000
    assert place.length == 3 * 100_000 - 2
    assert len(place.spans) <= 2 * (place.limit + 2)


def test_a_piece_takes_at_most_eight_text_parts() -> None:
    size = 1000
    place = Place(PageAnchor(1, 1), start=0, limit=100_000, most_failures=0)
    # Short elements of the page, each in a text part of its own.
    place.add_elements("paged", [], ((1, 1, size * n, 10) for n in range(20)))
    taken = list(slices_of(place, size, parts_calc.MAX_PIECE_PARTS))
    assert {part for part, _, _ in taken if part is not None} == set(range(8))
    assert place.short
