"""Exact lines of a decoded text (``docs/work/M10-4.md`` decision 4; pure: no I/O).

A line is that of ``line_blocks_calc``, which every line anchor counts by: only ``\\n`` ends one,
and an empty text has none. The lines come as they stand, line ends included.
"""

from __future__ import annotations

from brain.extraction.anchors import LineAnchor
from brain.extraction.line_blocks_calc import line_count

_STEP = 64 * 1024


def _after(text: str, ends: int, start: int) -> int:
    """The offset after the next ``ends`` line ends from ``start``, or the end of the text."""
    while start < len(text):
        held = text.count("\n", start, start + _STEP)
        if held >= ends:
            for _ in range(ends):
                start = text.index("\n", start) + 1
            return start
        ends -= held
        start += _STEP
    return len(text)


def lines_at(text: str, asked: LineAnchor) -> tuple[str, LineAnchor] | None:
    """The lines ``asked`` of ``text`` and the anchor they have: a last line past the end is the
    last line. ``None`` when the first is past the end."""
    count = line_count(text)
    if asked.first > count:
        return None
    given = LineAnchor(asked.first, min(asked.last, count))
    begin = _after(text, given.first - 1, 0)
    return text[begin : _after(text, given.last - given.first + 1, begin)], given
