"""Anchor texts, their parser, section paths (pure: no I/O).

One canonical ASCII text per anchor, and a parser that accepts exactly those texts:

- ``page=3``, ``page=3-4`` (one page is never written ``3-3``)
- ``slide=7``, ``slide=7/notes``
- ``section=2.1.3`` (``section=0`` is the text before the first heading)
- ``lines=10-24`` (one line is written ``lines=10``)
- ``sheet=<name>!A1:D20`` (a one-cell range is written ``A1``, columns in spreadsheet letters)

The sheet name is percent-encoded over its UTF-8 bytes with upper-case hex; only ASCII letters,
digits, ``-``, ``.`` and ``_`` stay as they are, so ``!``, ``:``, ``/``, ``=``, ``%``, ``#``, a
space and every non-ASCII character never appear raw. ``parse_anchor`` reads leniently and then
requires ``anchor_text(parsed) == text``, so any other spelling of an anchor is refused.
"""

from __future__ import annotations

import re

from brain.core.exact_types import is_exactly
from brain.extraction.anchors import (
    Anchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
)
from brain.extraction.document_policy import MAX_ELEMENTS, MAX_HEADING_LEVEL
from brain.extraction.errors import InvalidAnchor

MAX_ANCHOR_TEXT = 4_096
_BAD_LEVELS = "heading levels must be a tuple of integers from 1 to 6"
_PLAIN = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._")
_NUMBER = r"[0-9]{1,10}"
_PAGE = re.compile(rf"page=({_NUMBER})(?:-({_NUMBER}))?")
_SLIDE = re.compile(rf"slide=({_NUMBER})(/notes)?")
_SECTION = re.compile(rf"section=({_NUMBER}(?:\.{_NUMBER})*)")
_LINES = re.compile(rf"lines=({_NUMBER})(?:-({_NUMBER}))?")
_SHEET = re.compile(
    rf"sheet=([A-Za-z0-9._%-]+)!([A-Z]{{1,3}})({_NUMBER})(?::([A-Z]{{1,3}})({_NUMBER}))?"
)
_PERCENT = re.compile(r"%([0-9A-F]{2})")


def escape_sheet(name: str) -> str:
    """The reversible escape of a sheet name (see the module docstring)."""
    return "".join(
        char if char in _PLAIN else "".join(f"%{byte:02X}" for byte in char.encode("utf-8"))
        for char in name
    )


def _unescape(text: str) -> str | None:
    raw = bytearray()
    index = 0
    while index < len(text):
        if text[index] == "%":
            match = _PERCENT.fullmatch(text, index, index + 3)
            if match is None:
                return None
            raw.append(int(match.group(1), 16))
            index += 3
        else:
            raw.append(ord(text[index]))
            index += 1
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def column_letters(column: int) -> str:
    """Spreadsheet letters of a 1-based column number (1 is ``A``, 27 is ``AA``)."""
    letters = ""
    while column > 0:
        column, remainder = divmod(column - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def _column_number(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + (ord(letter) - ord("A") + 1)
    return number


def _range(first: int, last: int) -> str:
    return str(first) if first == last else f"{first}-{last}"


def _cell(row: int, column: int) -> str:
    return f"{column_letters(column)}{row}"


def anchor_text(anchor: Anchor) -> str:
    """The one canonical text of an anchor; ``InvalidAnchor`` for anything that is not exactly an
    anchor of one of the five classes."""
    if type(anchor) is PageAnchor:
        return f"page={_range(anchor.first, anchor.last)}"
    if type(anchor) is SlideAnchor:
        return f"slide={anchor.number}" + ("/notes" if anchor.notes else "")
    if type(anchor) is SectionAnchor:
        return "section=" + ".".join(str(ordinal) for ordinal in anchor.path)
    if type(anchor) is LineAnchor:
        return f"lines={_range(anchor.first, anchor.last)}"
    if type(anchor) is SheetAnchor:
        first = _cell(anchor.first_row, anchor.first_column)
        last = _cell(anchor.last_row, anchor.last_column)
        cells = first if first == last else f"{first}:{last}"
        return f"sheet={escape_sheet(anchor.sheet)}!{cells}"
    raise InvalidAnchor("not an anchor")


def _parse(text: str) -> Anchor | None:
    if (match := _PAGE.fullmatch(text)) is not None:
        first = int(match.group(1))
        return PageAnchor(first, int(match.group(2) or first))
    if (match := _SLIDE.fullmatch(text)) is not None:
        return SlideAnchor(int(match.group(1)), match.group(2) is not None)
    if (match := _SECTION.fullmatch(text)) is not None:
        return SectionAnchor(tuple(int(part) for part in match.group(1).split(".")))
    if (match := _LINES.fullmatch(text)) is not None:
        first = int(match.group(1))
        return LineAnchor(first, int(match.group(2) or first))
    if (match := _SHEET.fullmatch(text)) is not None:
        name = _unescape(match.group(1))
        if name is None:
            return None
        first_column = _column_number(match.group(2))
        first_row = int(match.group(3))
        last_column = _column_number(match.group(4) or match.group(2))
        last_row = int(match.group(5) or match.group(3))
        return SheetAnchor(name, first_row, first_column, last_row, last_column)
    return None


def parse_anchor(text: str) -> Anchor:
    """The anchor whose canonical text is exactly ``text``; ``InvalidAnchor`` for anything else
    (leading zeros, a range written another way, lower-case hex, a raw special character, a
    trailing newline, a value that is not exactly a ``str``)."""
    if not is_exactly(text, str) or len(text) > MAX_ANCHOR_TEXT:
        raise InvalidAnchor("anchor text must be a canonical anchor")
    anchor = _parse(text)
    if anchor is None or anchor_text(anchor) != text:
        raise InvalidAnchor("anchor text must be a canonical anchor")
    return anchor


class SectionNumbering:
    """The section paths of headings given one at a time, in document order (the rule of
    :func:`section_paths`, for a scanner that meets one heading after another)."""

    def __init__(self) -> None:
        self._stack: list[tuple[int, tuple[int, ...]]] = []
        self._counts: dict[tuple[int, ...], int] = {}

    def path(self, level: int) -> tuple[int, ...]:
        """The path of the next heading, of level 1 to 6."""
        if type(level) is not int or not 1 <= level <= MAX_HEADING_LEVEL:
            raise InvalidAnchor(_BAD_LEVELS)
        while self._stack and self._stack[-1][0] >= level:
            self._stack.pop()
        parent = self._stack[-1][1] if self._stack else ()
        self._counts[parent] = self._counts.get(parent, 0) + 1
        path = (*parent, self._counts[parent])
        self._stack.append((level, path))
        return path


def section_paths(levels: tuple[int, ...]) -> tuple[tuple[int, ...], ...]:
    """The section path of each heading, for heading levels (1 to 6) in document order.

    A heading's path is the ordinals of its nearest preceding ancestors (headings of lower
    level) followed by its own ordinal among its siblings. A skipped level does not appear in
    the path. Appending a heading never changes the path of an earlier one.
    """
    if not is_exactly(levels, tuple) or len(levels) > MAX_ELEMENTS:
        raise InvalidAnchor(_BAD_LEVELS)
    numbering = SectionNumbering()
    return tuple(numbering.path(level) for level in levels)
