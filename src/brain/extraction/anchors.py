"""Anchors: where in one source revision an element is (spec D4).

Five kinds: page range, slide (or its speaker notes), section path, line range and sheet range.
Each is an exact frozen dataclass validated on construction; every field is exactly the type
named (never a subclass, never a ``bool`` for an ``int``). The canonical text of an anchor and
its parser are in :mod:`brain.extraction.anchor_calc`.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from brain.extraction.document_policy import MAX_ELEMENTS
from brain.extraction.errors import InvalidAnchor

MAX_PAGE = 100_000
MAX_SLIDE = 100_000
MAX_SECTION_DEPTH = 6
MAX_LINE = 10_000_000
MAX_SHEET_NAME = 255
MAX_ROW = 1_048_576
MAX_COLUMN = 16_384


def _in_range(value: object, low: int, high: int) -> bool:
    return type(value) is int and low <= value <= high


def _valid_sheet_name(name: object) -> bool:
    if type(name) is not str or not 1 <= len(name) <= MAX_SHEET_NAME:
        return False
    if name.isspace():
        return False
    return not any(unicodedata.category(char).startswith("C") for char in name)


@dataclass(frozen=True, slots=True)
class PageAnchor:
    """Pages ``first`` to ``last``, 1-based and inclusive."""

    first: int
    last: int

    def __post_init__(self) -> None:
        if not (_in_range(self.first, 1, MAX_PAGE) and _in_range(self.last, 1, MAX_PAGE)):
            raise InvalidAnchor("page numbers must be integers from 1 to the page limit")
        if self.first > self.last:
            raise InvalidAnchor("the first page must not be after the last")


@dataclass(frozen=True, slots=True)
class SlideAnchor:
    """Slide ``number``, or its speaker notes when ``notes`` is true."""

    number: int
    notes: bool

    def __post_init__(self) -> None:
        if not _in_range(self.number, 1, MAX_SLIDE):
            raise InvalidAnchor("slide number must be an integer from 1 to the slide limit")
        if type(self.notes) is not bool:
            raise InvalidAnchor("slide notes flag must be a bool")


@dataclass(frozen=True, slots=True)
class SectionAnchor:
    """A section by the ordinals of its ancestors and itself (``(2, 1)`` is the first subsection
    of the second top-level section). ``(0,)`` is the text before the first heading, and 0 is
    an ordinal nowhere else."""

    path: tuple[int, ...]

    def __post_init__(self) -> None:
        path = self.path
        if type(path) is tuple and len(path) == 1 and _in_range(path[0], 0, 0):
            return
        if type(path) is not tuple or not 1 <= len(path) <= MAX_SECTION_DEPTH:
            raise InvalidAnchor("section path must be a tuple of 1 to 6 ordinals")
        if not all(_in_range(ordinal, 1, MAX_ELEMENTS) for ordinal in path):
            raise InvalidAnchor("section ordinals must be integers from 1 to the element limit")


@dataclass(frozen=True, slots=True)
class LineAnchor:
    """Lines ``first`` to ``last``, 1-based and inclusive."""

    first: int
    last: int

    def __post_init__(self) -> None:
        if not (_in_range(self.first, 1, MAX_LINE) and _in_range(self.last, 1, MAX_LINE)):
            raise InvalidAnchor("line numbers must be integers from 1 to the line limit")
        if self.first > self.last:
            raise InvalidAnchor("the first line must not be after the last")


@dataclass(frozen=True, slots=True)
class SheetAnchor:
    """A rectangle of cells on one sheet, rows and columns 1-based and inclusive."""

    sheet: str
    first_row: int
    first_column: int
    last_row: int
    last_column: int

    def __post_init__(self) -> None:
        if not _valid_sheet_name(self.sheet):
            raise InvalidAnchor("sheet name must be 1 to 255 printable characters")
        rows = _in_range(self.first_row, 1, MAX_ROW) and _in_range(self.last_row, 1, MAX_ROW)
        columns = _in_range(self.first_column, 1, MAX_COLUMN) and _in_range(
            self.last_column, 1, MAX_COLUMN
        )
        if not (rows and columns):
            raise InvalidAnchor("sheet rows and columns must be integers within the sheet limits")
        if self.first_row > self.last_row or self.first_column > self.last_column:
            raise InvalidAnchor("the first row and column must not be after the last")


Anchor = PageAnchor | SlideAnchor | SectionAnchor | LineAnchor | SheetAnchor
ANCHOR_CLASSES: tuple[type, ...] = (PageAnchor, SlideAnchor, SectionAnchor, LineAnchor, SheetAnchor)
