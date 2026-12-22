"""The Markdown scanner (M07-3 decision 8; pure: no I/O): a subset of CommonMark 0.31, line by
line, in linear time.

It finds ATX and setext headings, fenced code and front matter. Everything else is text, kept as
raw Markdown: no inline markup is removed and no link is resolved. No line is read again: a
paragraph that turns out to be a setext heading takes back the blocks made of it, and its text is
gathered as it goes, only while it can still fit a heading.
"""

from __future__ import annotations

import re

from brain.extraction.document_policy import MAX_ELEMENT_CHARS
from brain.extraction.line_blocks_calc import Block, Builder

_FRONT_END = ("---", "...")
_FRONT_CLOSE = re.compile(r"\n(?:---|\.\.\.)(?=\r?\n|\Z)")
_MARKS = frozenset("#`~=-*_>+0123456789")  # what a line that is more than text begins with
_LIST_OR_QUOTE = re.compile(r">|(?:[-+*]|[0-9]{1,9}[.)])(?:[ \t]|\Z)")


def has_front_matter(text: str) -> bool:
    """True if line 1 is exactly ``---`` and a later line is exactly ``---`` or ``...``."""
    first = text.startswith(("---\n", "---\r\n"))
    return first and _FRONT_CLOSE.search(text, 3) is not None


def atx_heading(rest: str) -> tuple[int, str] | None:
    """The level and text of an ATX heading line without its indentation, if it is one with
    text."""
    level = len(rest) - len(rest.lstrip("#"))
    if not 1 <= level <= 6 or (len(rest) > level and rest[level] not in " \t"):
        return None
    body = rest[level:].strip(" \t")
    open_ = body.rstrip("#")
    if open_ != body and (not open_ or open_[-1] in " \t"):
        body = open_.rstrip(" \t")
    return (level, body) if body.strip() else None


def fence_open(rest: str) -> tuple[str, int] | None:
    """The character and length of an opening fence."""
    mark = rest[0]
    length = len(rest) - len(rest.lstrip(mark))
    if length < 3 or (mark == "`" and "`" in rest[length:]):
        return None
    return mark, length


def _setext_level(rest: str) -> int | None:
    body = rest.rstrip(" ")
    if body and not body.strip("="):
        return 1
    return 2 if body and not body.strip("-") else None


def _thematic_break(rest: str) -> bool:
    mark = rest[0]
    if mark not in "*-_":
        return False
    body = rest.replace(" ", "").replace("\t", "")
    return len(body) >= 3 and not body.strip(mark)


class _Paragraph:
    """An open paragraph: where it began, the lines of its block before it and, while a heading
    can hold it, its own lines."""

    def __init__(self, builder: Builder, block: Block, number: int) -> None:
        self.first = number
        self.before = block.pending()
        self.elements = len(builder.elements)
        self.characters = builder.characters
        self.lines: list[str] | None = []
        self._length = 0

    def add(self, stripped: str) -> None:
        if self.lines is None:
            return
        self._length += len(stripped) + 1
        if self._length > MAX_ELEMENT_CHARS:
            self.lines = None
        else:
            self.lines.append(stripped)


class MarkdownScanner:
    """Feed it the lines in order, then close it."""

    def __init__(self, builder: Builder, front_matter: bool) -> None:
        self.builder = builder
        self._block = Block(builder)
        self._front = front_matter
        self._fence: tuple[str, int] | None = None
        self._paragraph: _Paragraph | None = None
        self._container = False  # in a list item or a block quote, until a blank line

    def _end(self) -> None:
        self._block.flush()
        self._paragraph = None
        self._container = False

    def close(self) -> None:
        self._block.flush()

    def feed(self, number: int, line: str) -> None:
        if self._front:
            self._front_line(number, line)
        elif self._fence is not None:
            self._fenced_line(number, line)
        elif not line.strip(" \t"):
            self._end()
        else:
            self._line(number, line)

    def _front_line(self, number: int, line: str) -> None:
        if line.strip(" \t"):
            self._block.push(number, line)
        else:
            self._block.flush()
        if number > 1 and line in _FRONT_END:
            self._front = False
            self._end()

    def _fenced_line(self, number: int, line: str) -> None:
        assert self._fence is not None
        self._block.push(number, line)
        mark, length = self._fence
        rest = line.lstrip(" ")
        body = rest.rstrip(" ")
        if len(line) - len(rest) <= 3 and len(body) >= length and not body.strip(mark):
            self._fence = None
            self._end()

    def _line(self, number: int, line: str) -> None:
        rest = line.lstrip(" ")
        indented = len(line) - len(rest) > 3 or rest.startswith("\t")
        if not indented and rest[0] in _MARKS and self._marked(number, line, rest):
            return
        if self._paragraph is None and not self._container and not indented:
            self._paragraph = _Paragraph(self.builder, self._block, number)
        if self._paragraph is not None:
            self._paragraph.add(line.strip(" \t"))
        self._block.push(number, line)

    def _marked(self, number: int, line: str, rest: str) -> bool:
        """A line that is more than paragraph text; true if it is dealt with."""
        mark = rest[0]
        if mark == "#" and (heading := atx_heading(rest)) is not None:
            self._end()
            self.builder.heading(heading[0], number, number, heading[1])
        elif mark in "`~" and (fence := fence_open(rest)) is not None:
            self._end()
            self._fence = fence
            self._block.push(number, line)
        elif self._paragraph is not None and self._setext(number, rest):
            pass
        elif _thematic_break(rest):
            self._paragraph = None
            self._container = False
            self._block.push(number, line)
        elif _LIST_OR_QUOTE.match(rest) is not None:
            self._paragraph = None
            self._container = True
            self._block.push(number, line)
        else:
            return False
        return True

    def _setext(self, number: int, rest: str) -> bool:
        paragraph = self._paragraph
        level = _setext_level(rest)
        if paragraph is None or level is None or paragraph.lines is None:
            return False
        text = "\n".join(paragraph.lines)
        if not text.strip() or self.builder.stopped is not None:
            return False
        self._block.clear()
        self.builder.take_back(paragraph.elements, paragraph.characters)
        first, before = paragraph.before
        for offset, line in enumerate(before):
            self._block.push(first + offset, line)
        self._block.flush()
        self.builder.heading(level, paragraph.first, number, text)
        self._paragraph = None
        return True
