"""The blobs that need the most memory of a read for each stored byte (``docs/work/M10-14.md``).
Synthetic, and of exactly the size asked for."""

from __future__ import annotations

from brain.extraction import Document, Element, SheetAnchor, encode
from brain.extraction.result import ExtractionResult

WIDE = "\U0001f333"
"""One character outside the Basic Multilingual Plane: a text that holds it takes four bytes a
character."""
NARROW = "\u0101"
"""The dearest cell: Python shares the strings of one character only up to U+00FF."""
_ROW = 7  # stored bytes of one such row and its comma


def _column(rows: int, text: str) -> bytes:
    cells = ((WIDE,), *(((NARROW,),) * (rows - 1)))
    sheet = Element("sheet", SheetAnchor("S", 1, 1, rows, 1), None, text, rows=cells)
    document = Document("sheets", (sheet,))
    return encode(ExtractionResult("0" * 64, "application/x-a", "fake", "1", document))


def dearest_result(size: int) -> bytes:
    """A stored result of ``size`` bytes: a column of cells of one character, its text wide."""
    rows = (size - len(_column(2, ""))) // _ROW - 1
    return _column(rows, "x" * (size - len(_column(rows, ""))))


def dearest_text(size: int) -> bytes:
    """A source text of ``size`` bytes. Its last character is wide, so it is decoded narrow and
    then copied, and lines from the second on hold it too: they are a second wide text."""
    last = WIDE.encode()
    words = b"word word\n"
    return (words * (size // len(words) + 1))[: size - len(last)] + last
