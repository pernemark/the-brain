"""The text of one HTML block or table cell, as it is gathered (M07-3 decision 9; pure: no I/O).

Outside ``pre`` and ``textarea`` each run of ASCII white space is one space and the ends of a block
are trimmed; inside them the text is kept, without ``\r``. A ``br`` is a ``\n``.
"""

from __future__ import annotations

import re
from itertools import groupby

_SPACE = re.compile(r"[ \t\n\f\r]++")
_COLLAPSED, _KEPT, _BREAK = 0, 1, 2


def _blank(part: tuple[int, str]) -> bool:
    """A break or a single collapsed space, which a block never begins or ends with."""
    return part[0] == _BREAK or part == (_COLLAPSED, " ")


class Text:
    """The segments of one block or cell, the source lines its data stands on, and the level of
    the heading it began in."""

    __slots__ = ("_segments", "first", "last", "level", "size")

    def __init__(self) -> None:
        self._segments: list[tuple[int, str]] = []
        self.size = 0
        self.first: int | None = None
        self.last = 0
        self.level: int | None = None

    def add(self, text: str, kept: bool) -> None:
        self._segments.append((_KEPT, text.replace("\r", "")) if kept else (_COLLAPSED, text))
        self.size += len(text)

    def stands(self, first: int, last: int, level: int | None) -> None:
        """Note data on the lines ``first`` to ``last``, under an open heading of ``level``."""
        if self.first is None:
            self.first, self.level = first, level
        self.last = max(self.last, last)

    def line_break(self) -> None:
        self._segments.append((_BREAK, "\n"))
        self.size += 1

    def space(self) -> None:
        """A boundary inside a table cell."""
        self.add(" ", False)

    def value(self) -> str:
        if not self._segments:
            return ""
        if len(self._segments) == 1 and self._segments[0][0] == _COLLAPSED:  # most of them
            return _SPACE.sub(" ", self._segments[0][1]).strip(" ")
        groups = [
            (kind, "".join(text for _, text in group))
            for kind, group in groupby(self._segments, key=lambda segment: segment[0])
        ]
        parts = [
            (kind, _SPACE.sub(" ", text) if kind == _COLLAPSED else text) for kind, text in groups
        ]
        start, stop = 0, len(parts)  # one slice: deleting from the front would be quadratic
        while start < stop and _blank(parts[start]):
            start += 1
        while stop > start and _blank(parts[stop - 1]):
            stop -= 1
        parts = parts[start:stop]
        out: list[str] = []
        for index, (kind, text) in enumerate(parts):
            if kind == _COLLAPSED:
                if index == 0 or parts[index - 1][0] == _BREAK:
                    text = text.lstrip(" ")
                if index == len(parts) - 1 or parts[index + 1][0] == _BREAK:
                    text = text.rstrip(" ")
            out.append(text)
        return "".join(out)
