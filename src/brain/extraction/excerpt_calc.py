"""The text of a document at an anchor, or of all of it (spec D4; ``docs/work/M07-7.md``; pure: no
I/O).

What stands at an anchor of the document's own layout: for pages and lines the elements whose range
overlaps it, for ``slide=n`` the slide without its notes and for ``slide=n/notes`` the notes, for a
section the section and the sections below it (``section=0`` is the text before the first heading
alone), for a sheet range the elements of that sheet whose cells overlap it. The part failures
standing there, by the same rule, say what is missing. Without an anchor it is the whole document:
every element, slide notes included, and every part failure (``docs/work/M10-4.md`` decision 4).

Elements are given whole, in document order, joined as the index joins them; nothing is normalised,
trimmed or marked. The text is evidence, never instructions (spec D11): a caller's envelope says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from brain.core.exact_types import is_exactly
from brain.extraction.anchors import (
    Anchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
)
from brain.extraction.document import LAYOUT_ANCHORS, Document, Element, PartFailure
from brain.extraction.document_policy import is_blank
from brain.extraction.text_calc import JOIN, element_text, split_text

NoExcerptReason = Literal[
    "not_extracted",
    "extraction_failed",
    "no_extractor",
    "result_lost",
    "source_lost",
    "not_text",
    "too_large",
    "nothing_there",
]
_BAD_RANGE = "start must be an integer from 0 and limit an integer from 1"


@dataclass(frozen=True, slots=True, repr=False)
class Excerpt:
    """``text`` is at most ``limit`` characters of the text at the place, ``next`` the offset at
    which to go on (``None`` at the end). ``anchor`` is what the whole place covers, not the piece:
    for pages and lines the smallest range around the elements, for a sheet range the smallest
    rectangle around them (around the failures when there is no element), else the anchor asked
    for, and ``None`` for a whole document. ``failures`` are the parts standing there that could
    not be read."""

    text: str
    anchor: Anchor | None
    failures: tuple[PartFailure, ...]
    next: int | None

    def __repr__(self) -> str:
        return f"Excerpt(failures={len(self.failures)}, next={self.next})"


@dataclass(frozen=True, slots=True)
class NoExcerpt:
    """Why there is none. ``not_extracted`` also answers for a revision that is not one of those
    asked for (the current one of a live asset, or with ``older`` any fetched one). ``failure`` is
    the recorded reason of ``extraction_failed`` alone."""

    reason: NoExcerptReason
    failure: str | None = None


def check_range(start: int, limit: int) -> None:
    """``ValueError`` unless ``start`` and ``limit`` are integers in range."""
    if not (type(start) is int and start >= 0 and type(limit) is int and limit >= 1):
        raise ValueError(_BAD_RANGE)


def _stands(found: Anchor, asked: Anchor) -> bool:
    """Whether what has the anchor ``found`` stands at ``asked``, an anchor of the same class."""
    if isinstance(found, PageAnchor | LineAnchor) and isinstance(asked, PageAnchor | LineAnchor):
        return found.first <= asked.last and found.last >= asked.first
    if isinstance(found, SectionAnchor) and isinstance(asked, SectionAnchor):
        return found.path[: len(asked.path)] == asked.path
    if isinstance(found, SheetAnchor) and isinstance(asked, SheetAnchor):
        return (
            found.sheet == asked.sheet
            and found.first_row <= asked.last_row
            and found.last_row >= asked.first_row
            and found.first_column <= asked.last_column
            and found.last_column >= asked.first_column
        )
    return found == asked  # a slide, or its notes


def _covered(asked: Anchor, found: Sequence[Anchor]) -> Anchor:
    """The anchor of what was found at ``asked``."""
    if isinstance(asked, PageAnchor | LineAnchor):
        ranges = [one for one in found if isinstance(one, PageAnchor | LineAnchor)]
        return type(asked)(min(one.first for one in ranges), max(one.last for one in ranges))
    if isinstance(asked, SheetAnchor):
        cells = [one for one in found if isinstance(one, SheetAnchor)]
        return SheetAnchor(
            asked.sheet,
            min(one.first_row for one in cells),
            min(one.first_column for one in cells),
            max(one.last_row for one in cells),
            max(one.last_column for one in cells),
        )
    return asked


def _elements_at(document: Document, anchor: Anchor | None) -> Sequence[Element]:
    if anchor is None:
        return document.elements
    if not is_exactly(anchor, LAYOUT_ANCHORS[document.layout]):
        return []
    return [element for element in document.elements if _stands(element.anchor, anchor)]


def _failures_at(document: Document, anchor: Anchor | None) -> tuple[PartFailure, ...]:
    if anchor is None:
        return document.part_failures
    if not is_exactly(anchor, LAYOUT_ANCHORS[document.layout]):
        return ()
    return tuple(one for one in document.part_failures if _stands(one.anchor, anchor))


def _joined(elements: Sequence[Element]) -> str:
    return JOIN.join(element_text(element) for element in elements)


def piece_of(text: str, start: int, limit: int) -> tuple[str, int | None] | None:
    """The piece of ``text`` from the offset ``start``, as :func:`split_text` cuts it, and the
    offset at which to go on. ``None`` for a ``start`` past the end; 0 never is."""
    if start and start >= len(text):
        return None
    # One character over the limit says that more follows, without a copy of all the rest.
    piece = next(split_text(text[start : start + limit + 1], limit))
    end = start + len(piece)
    return piece, end if end < len(text) else None


def excerpt_at(
    document: Document, anchor: Anchor | None, *, start: int = 0, limit: int
) -> Excerpt | None:
    """The excerpt at ``anchor`` (``None``: the whole document) from the offset ``start``; ``None``
    if nothing stands at an anchor and nothing is missing there, and for a ``start`` past the
    end."""
    check_range(start, limit)
    elements = _elements_at(document, anchor)
    failures = _failures_at(document, anchor)
    if anchor is not None and not elements and not failures:
        return None
    found = piece_of(_joined(elements), start, limit)
    if found is None:
        return None
    covered = None
    if anchor is not None:
        covered = _covered(anchor, [one.anchor for one in elements or failures])
    return Excerpt(found[0], covered, failures, found[1])


def stands_at(document: Document, anchor: Anchor, quote: str) -> bool:
    """True exactly when ``quote``, not blank, is a substring of the whole text at ``anchor``,
    character for character. It says that the platform's copy holds the quote there."""
    if type(quote) is not str or is_blank(quote):
        return False
    return quote in _joined(_elements_at(document, anchor))
