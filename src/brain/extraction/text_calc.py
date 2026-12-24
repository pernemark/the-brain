"""The text of elements, and the pieces a long text is cut into (pure: no I/O).

The index (``brain.search.chunks_calc``) and the excerpts (``brain.extraction.excerpt_calc``) both
make text this way: the text of one anchor is the same in both, so a passage from one place is
found again there (``docs/work/M07-7.md`` decision 3).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Final

from brain.extraction.document import Element

JOIN: Final = "\n\n"
"""The blank line between the texts of consecutive elements."""


def element_text(element: Element) -> str:
    """The text of an element; a table's or sheet's cells follow it, tabs and newlines between."""
    if element.rows is None:
        return element.text
    rows = "\n".join("\t".join(row) for row in element.rows)
    return f"{element.text}\n{rows}" if element.text.strip() else rows


def split_text(text: str, limit: int) -> Iterator[str]:
    """``text`` in pieces of at most ``limit`` characters that join back to it."""
    start = 0
    while len(text) - start > limit:
        cut = start + limit
        for index in range(cut - 1, start - 1, -1):
            if text[index].isspace():
                cut = index + 1
                break
        # Never between the two halves of a surrogate pair.
        if cut - 1 > start and "\ud800" <= text[cut - 1] <= "\udbff":
            cut -= 1
        yield text[start:cut]
        start = cut
    yield text[start:]
