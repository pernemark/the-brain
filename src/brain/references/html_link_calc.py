"""Unquoted ``href`` values and numeric character references in links (pure, linear time, M12-67).

The link job prepares raw HTML with the same two rules, so that there is one of each.
"""

from __future__ import annotations

import html
import re
import unicodedata
from bisect import bisect_right
from collections.abc import Iterable, Iterator

# The tags that have an ``href``, up to their ``>``. The name ends at white space or ``/``.
_TAG = re.compile(r"<(?:a|area|link)(?=[\s/])[^>]*", re.IGNORECASE)
# A quoted value is stepped over, so that nothing inside it is read as an attribute.
_ATTRIBUTE = re.compile(
    r"""=\s*(?:"[^"]*"|'[^']*')|\bhref[ \t\r\n]*=[ \t\r\n]*(?P<value>[^\s"'>][^\s>]*)""",
    re.IGNORECASE,
)
# A value that holds one of these is none, and one that begins with ``{`` is a template's.
_NOT_IN_VALUE = re.compile(r"""["'<`]""")
# Digits are bounded so that ``int`` inside ``html.unescape`` cannot fail; longer runs stay.
_NUMERIC = re.compile(r"&#(?:[xX][0-9a-fA-F]{1,16}(?![0-9a-fA-F])|[0-9]{1,16}(?![0-9]));?")
_NEVER = "\"'<>`"

Span = tuple[int, int]
# For each reference replaced: where its text ends in the result, and by how much the result is
# then shorter than the original.
Shifts = tuple[list[int], list[int]]


def unquoted_values(text: str) -> Iterator[Span]:
    """Where the unquoted ``href`` values inside ``<a``, ``<area`` and ``<link`` tags are."""
    for tag in _TAG.finditer(text):
        for found in _ATTRIBUTE.finditer(text, tag.start(), tag.end()):
            value = found.group("value")
            if value is None or value.startswith("{") or _NOT_IN_VALUE.search(value):
                continue
            yield found.span("value")


def _character(reference: str, ampersand: str) -> str:
    char = html.unescape(reference)
    if char == "&":
        if ampersand == "&":
            return "&"
        return ampersand if reference.endswith(";") else ampersand.rstrip(";")
    # A space makes the parser refuse a quoted link and ends any other target.
    if len(char) != 1 or char in _NEVER or char.isspace() or unicodedata.category(char) == "Cc":
        return " "
    return char


def decode_references(text: str, spans: Iterable[Span], ampersand: str) -> tuple[str, Shifts]:
    """``text`` with the numeric character references inside ``spans`` decoded once.

    ``spans`` may overlap. ``ampersand`` is written for a reference that stands for ``&``: ``&``,
    or ``&amp;`` for a caller that decodes again. No line break is added or removed.
    """
    pieces: list[str] = []
    ends: list[int] = []
    shorter: list[int] = []
    copied = size = lost = scanned = 0
    for start, end in sorted(spans):
        # Each character is looked at once, however the spans overlap. No span ends or starts
        # inside a reference: both happen at a character that no reference holds.
        start, scanned = max(start, scanned), max(end, scanned)
        for found in _NUMERIC.finditer(text, start, end):
            replacement = _character(found.group(), ampersand)
            pieces.append(text[copied : found.start()])
            pieces.append(replacement)
            size += found.start() - copied + len(replacement)
            lost += len(found.group()) - len(replacement)
            copied = found.end()
            ends.append(size)
            shorter.append(lost)
    pieces.append(text[copied:])
    return "".join(pieces), (ends, shorter)


def original_position(shifts: Shifts, at: int) -> int:
    """The position in the original text of position ``at`` of the decoded one."""
    ends, shorter = shifts
    index = bisect_right(ends, at) - 1
    return at + shorter[index] if index >= 0 else at


def decoded_position(shifts: Shifts, at: int) -> int:
    """The position in the decoded text of position ``at`` of the original one, which is in no
    reference or is the first character of one."""
    ends, shorter = shifts
    index = bisect_right(range(len(ends)), at, key=lambda i: ends[i] + shorter[i]) - 1
    return at - shorter[index] if index >= 0 else at
