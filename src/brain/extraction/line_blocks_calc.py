"""Lines, blocks and the bounded document of the text adapters (M07-3 decision 6; pure: no I/O).

Line *n* is the *n*-th piece of the text split at ``\n``; one ``\r`` directly before the ``\n`` is
dropped, a final piece without ``\n`` is a line, and no other separator ends a line.

:class:`Builder` holds the elements of a ``lines`` document and keeps it inside the model bounds:
before an element would pass one, it stops and records the rest as one part failure, so the guard
never sees an over-bound document from these adapters. :class:`Block` gathers consecutive lines
into text blocks.
"""

from __future__ import annotations

from collections.abc import Iterator

from brain.extraction.anchor_calc import SectionNumbering
from brain.extraction.anchors import MAX_LINE, LineAnchor, SectionAnchor
from brain.extraction.document import Document, Element, PartFailure
from brain.extraction.document_policy import (
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_ELEMENTS,
    MAX_PART_FAILURES,
)

SLICE_BYTES = 64 * 1024
"""Characters of decoded text an adapter works through before it gives the event loop a turn."""
BLOCK_LINES = 60
LINE_LIMIT = MAX_LINE
"""The last line an anchor can name."""


def line_count(text: str) -> int:
    """The number of lines of ``text``."""
    return text.count("\n") + (1 if text and not text.endswith("\n") else 0)


def line_slices(text: str) -> Iterator[list[str]]:
    """The lines of ``text`` in groups of at most ``SLICE_BYTES`` characters (a longer line is a
    group of its own). Each search starts where the group before ended."""
    start = 0
    while start < len(text):
        end = text.rfind("\n", start, start + SLICE_BYTES)
        if end < 0:
            end = text.find("\n", start + SLICE_BYTES)
        stop = len(text) if end < 0 else end + 1
        lines = text[start:stop].split("\n")
        ended = lines[-1] == ""
        if ended:
            lines.pop()
        terminated = len(lines) if ended else len(lines) - 1
        for index in range(terminated):
            if lines[index].endswith("\r"):
                lines[index] = lines[index][:-1]
        yield lines
        start = stop


class Builder:
    """The elements and part failures of one ``lines`` document, inside the model bounds.

    ``stopped`` is the first line not extracted, or ``None``. After a stop nothing is added.
    """

    def __init__(self, last_line: int) -> None:
        self.last_line = last_line
        self.elements: list[Element] = []
        self.failures: list[PartFailure] = []
        self.characters = 0
        self.stopped: int | None = None
        self._numbering = SectionNumbering()
        self._section: SectionAnchor | None = None

    def stop(self, line: int) -> None:
        if self.stopped is None:
            self.stopped = line

    def _fits(self, first: int, last: int, characters: int) -> bool:
        if self.stopped is None and (
            last > LINE_LIMIT
            or len(self.elements) >= MAX_ELEMENTS
            or self.characters + characters > MAX_DOCUMENT_CHARS
        ):
            self.stop(first)
        return self.stopped is None

    def add(
        self,
        kind: str,
        first: int,
        last: int,
        text: str,
        rows: tuple[tuple[str, ...], ...] | None = None,
    ) -> None:
        """A text block or a table of the lines ``first`` to ``last``."""
        cells = sum(len(cell) for row in rows or () for cell in row)
        if self._fits(first, last, len(text) + cells):
            anchor = LineAnchor(first, last)
            self.elements.append(Element(kind, anchor, self._section, text, None, rows))
            self.characters += len(text) + cells

    def heading(self, level: int, first: int, last: int, text: str) -> None:
        """A heading; what follows it falls under its section."""
        if self._fits(first, last, len(text)):
            self._section = SectionAnchor(self._numbering.path(level))
            anchor = LineAnchor(first, last)
            self.elements.append(Element("heading", anchor, self._section, text, level))
            self.characters += len(text)

    def take_back(self, elements: int, characters: int) -> None:
        """Remove the text blocks added since the builder had ``elements`` and ``characters``
        (a paragraph that turns out to be a heading)."""
        del self.elements[elements:]
        self.characters = characters

    def lose(self, line: int) -> None:
        """A part failure for one line that is too long to be an element."""
        if line > LINE_LIMIT or len(self.failures) >= MAX_PART_FAILURES - 1:
            self.stop(line)  # the last place is kept for the rest of the document
        elif self.stopped is None:
            self.failures.append(PartFailure(LineAnchor(line, line), "too_large"))

    def unreadable(self, first: int) -> None:
        """A part failure from line ``first`` to the last line."""
        if self.stopped is None:
            self.failures.append(PartFailure(self._rest(first), "unreadable"))

    def _rest(self, first: int) -> LineAnchor:
        first = min(first, LINE_LIMIT)
        return LineAnchor(first, max(first, min(self.last_line, LINE_LIMIT)))

    def document(self) -> Document:
        failures = list(self.failures)
        if self.stopped is not None:
            failures.append(PartFailure(self._rest(self.stopped), "too_large"))
        return Document("lines", tuple(self.elements), tuple(failures))


class Block:
    """Consecutive lines that become one text block of at most ``BLOCK_LINES`` lines."""

    def __init__(self, builder: Builder) -> None:
        self._builder = builder
        self._lines: list[str] = []
        self._first = 0
        self._characters = 0

    def pending(self) -> tuple[int, list[str]]:
        """The first line number and the lines of the block not yet added."""
        return self._first, list(self._lines)

    def push(self, number: int, line: str) -> None:
        length = len(line)
        if length > MAX_ELEMENT_CHARS:
            self.flush()
            self._builder.lose(number)
            return
        if self._lines and (
            len(self._lines) >= BLOCK_LINES or self._characters + 1 + length > MAX_ELEMENT_CHARS
        ):
            self.flush()
        if self._lines:
            self._characters += 1 + length
        else:
            self._first, self._characters = number, length
        self._lines.append(line)

    def flush(self) -> None:
        if not self._lines:
            return
        text = "\n".join(self._lines)
        if text.strip():  # only other white space than spaces and tabs: no element
            self._builder.add("text", self._first, self._first + len(self._lines) - 1, text)
        self.clear()

    def clear(self) -> None:
        self._lines = []


class PlainScanner:
    """Plain text and source code: blank lines end blocks and nothing else is read."""

    def __init__(self, builder: Builder) -> None:
        self.builder = builder
        self._block = Block(builder)

    def feed(self, number: int, line: str) -> None:
        if line.strip(" \t"):
            self._block.push(number, line)
        else:
            self._block.flush()

    def close(self) -> None:
        self._block.flush()
