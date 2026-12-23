"""The bounds of what the ``docling`` child reports (M07-5 decision 9; pure: no I/O).

The child gives blocks and lost parts in document order; :func:`bounded` keeps them inside the
document model's bounds. A block over a bound of its own (text, cell, table size) is a part
failure at its anchor. Before the first block that would pass a bound of the whole document it
stops, and records the rest as one trailing ``too_large`` part failure at that block's anchor.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from brain.extraction.document_policy import (
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_ELEMENTS,
    MAX_PART_FAILURES,
    MAX_TABLE_CELLS,
)


@dataclass(frozen=True, slots=True)
class Block:
    """One element, with its anchor and section as canonical texts."""

    kind: str
    anchor: str
    section: str | None
    level: int | None
    text: str
    rows: tuple[tuple[str, ...], ...] | None = None


@dataclass(frozen=True, slots=True)
class Lost:
    """A part that could not be extracted."""

    anchor: str
    reason: str


def _valid(text: str) -> bool:
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _refused(block: Block) -> str | None:
    """Why this block alone cannot be an element, or ``None``."""
    cells = [cell for row in block.rows or () for cell in row]
    if len(cells) > MAX_TABLE_CELLS:
        return "too_large"
    if any(len(text) > MAX_ELEMENT_CHARS for text in (block.text, *cells)):
        return "too_large"
    return None if all(_valid(text) for text in (block.text, *cells)) else "unsupported"


def _blank(block: Block) -> bool:
    return not block.text.strip() and not any(cell for row in block.rows or () for cell in row)


def bounded(items: Iterable[Block | Lost]) -> tuple[list[Block], list[Lost]]:
    """The elements and part failures of ``items``, within the bounds. ``items`` is read lazily
    and no further than the first block past a bound of the document."""
    blocks: list[Block] = []
    lost: list[Lost] = []
    characters = 0
    for item in items:
        if type(item) is Block:
            if _blank(item):
                continue
            reason = _refused(item)
            if reason is not None:
                item = Lost(item.anchor, reason)
        if type(item) is Block:
            size = len(item.text) + sum(len(cell) for row in item.rows or () for cell in row)
            if len(blocks) >= MAX_ELEMENTS or characters + size > MAX_DOCUMENT_CHARS:
                lost.append(Lost(item.anchor, "too_large"))
                break
            blocks.append(item)
            characters += size
        else:
            assert type(item) is Lost
            if len(lost) >= MAX_PART_FAILURES - 1:
                lost.append(Lost(item.anchor, "too_large"))  # the last place is for the rest
                break
            lost.append(item)
    return blocks, lost
