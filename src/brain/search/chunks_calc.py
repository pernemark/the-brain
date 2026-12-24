"""Chunks of an extracted document (``docs/work/M08-3.md`` 5). Pure: no I/O.

A chunk is consecutive elements joined by a blank line, at most ``limit`` characters, with the
anchor texts of its elements and the headings it falls under. An element longer than the limit is
split at the last whitespace before it, else at the limit; each piece keeps the anchor. A document
with nothing to read gives one empty chunk, so every asset is found by title and path.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final

from brain.extraction.anchor_calc import anchor_text
from brain.extraction.document import Document, Element
from brain.extraction.text_calc import JOIN, element_text, split_text

CHUNK_CHARS: Final = 4_000
MAX_CHUNKS: Final = 10_000
MAX_ANCHORS: Final = 256


@dataclass(frozen=True, slots=True, repr=False)
class Chunk:
    body: str
    anchors: tuple[str, ...]
    headings: tuple[str, ...]


def title_of(title: str | None, path: str) -> str:
    """The catalog's title, or the last segment of the path when there is none."""
    if title is not None and title.strip():
        return title
    return path.rstrip("/").rsplit("/", 1)[-1] or path


@dataclass(slots=True)
class _Open:
    """The chunk being filled."""

    headings: list[str]
    parts: list[str] = field(default_factory=list)
    anchors: list[str] = field(default_factory=list)
    size: int = 0

    def add(self, text: str, anchor: str, heading: bool) -> None:
        self.size += len(text) + (len(JOIN) if self.parts else 0)
        self.parts.append(text)
        self.anchors.append(anchor)
        if heading:
            self.headings.append(text)

    def close(self) -> Chunk:
        anchors = self.anchors
        if len(anchors) > MAX_ANCHORS:  # the last one stands for the end of the range
            anchors = [*anchors[: MAX_ANCHORS - 1], anchors[-1]]
        return Chunk(JOIN.join(self.parts), tuple(anchors), tuple(self.headings))


def _chunks(elements: tuple[Element, ...], limit: int) -> Iterator[Chunk]:
    nearest: str | None = None  # the last heading before the element at hand
    current: _Open | None = None
    for element in elements:
        anchor = anchor_text(element.anchor)
        heading = element.kind == "heading"
        text = element_text(element)
        pieces = split_text(text, limit)
        split = len(text) > limit
        for piece in pieces:
            # Pieces of one element never share a chunk: the join would change its text.
            if current is not None and (split or current.size + len(JOIN) + len(piece) > limit):
                yield current.close()
                current = None
            if current is None:
                current = _Open([] if nearest is None else [nearest])
            current.add(piece, anchor, heading)
        if heading:
            nearest = next(split_text(element.text, limit))
    if current is not None:
        yield current.close()


def chunk_document(
    document: Document | None, *, limit: int, max_chunks: int
) -> tuple[tuple[Chunk, ...], bool]:
    """The chunks of ``document`` and whether it was cut at ``max_chunks``."""
    found: list[Chunk] = []
    if document is not None:
        for chunk in _chunks(document.elements, limit):
            if len(found) == max_chunks:
                return tuple(found), True
            found.append(chunk)
    return tuple(found) or (Chunk("", (), ()),), False
