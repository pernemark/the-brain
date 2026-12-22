"""The HTML tokeniser (M07-3 decision 9; pure: no I/O).

It works on the whole decoded string by offsets and never reads again what it has passed: every
search starts where the token before ended. ``html.parser`` is not used, since on Python 3.12 it
scans its pending buffer again on every ``feed``.

The tokens cover the text in order, without gaps, up to a tag with no ``>``, which is dropped with
the rest of the file as the HTML standard says. Attributes are never read.

**Every quantifier of the tag pattern is possessive.** That is what makes it safe: a failed match
cannot backtrack into an earlier choice, so each match or failure reads each character at most
once. The same pattern with ordinary quantifiers is exponential and is forbidden.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from typing import NamedTuple

from brain.extraction.line_blocks_calc import SLICE_BYTES

DATA = 0  # text between markup, with its character references
RAW = 1  # the content of a raw-text element
START = 2
END = 3
SKIP = 4  # a comment or a declaration
UNCLOSED = 5  # the raw-text element just opened has no end tag, so its content is lost

RAW_TEXT = (
    "script",
    "style",
    "textarea",
    "title",
    "xmp",
    "iframe",
    "noembed",
    "noframes",
    "plaintext",
)
_KEPT_UNCLOSED = ("textarea", "plaintext")  # no end tag: kept, or meant to run to the end
_RAW_END = {
    name: re.compile(rf"</{name}(?=[>\t\n\f\r /])", re.IGNORECASE | re.ASCII) for name in RAW_TEXT
}
# Where markup begins: ``<`` or ``</`` before a letter, ``<!`` or ``<?``. Any other ``<`` is data.
_MARKUP = re.compile(r"<(?=[A-Za-z!?]|/[A-Za-z])")
# A name runs to white space, ``/`` or ``>``, as in the HTML standard, so ``script-x`` is not
# ``script``.
_NAME = re.compile(r"[A-Za-z][^\t\n\f\r />]*+")
# The rest of a tag, from the end of its name. A quote opens a value only where a value begins,
# directly after ``=`` and white space; an unquoted value takes every ``=`` and quote with it.
_TAG_REST = re.compile(
    r"""(?:[^>=]++|=[ \t\n\f\r]*+(?:"[^"]*+"|'[^']*+'|[^ \t\n\f\r>"'][^ \t\n\f\r>]*+)?+)*+>"""
)
# A numeric reference too large to be a character, and one with needless leading zeros:
# ``html.unescape`` raises on more than 4300 digits.
_HUGE_REFERENCE = re.compile(r"&#(?:[xX]0*+[0-9a-fA-F]{9,}+|0*+[0-9]{9,}+);?")
_LEADING_ZEROS = re.compile(r"&#([xX]?+)00++")
_REFERENCE = re.compile(r"&(?:#(?:[xX][0-9a-fA-F]*+|[0-9]*+);?+|[^\t\n\f <&#;]{1,32}+;?+)?+")


class Token(NamedTuple):
    kind: int
    start: int
    end: int
    name: str = ""
    self_closing: bool = False


def unescape(data: str) -> str:
    """``data`` with its character references decoded."""
    if "&" not in data:
        return data
    data = _HUGE_REFERENCE.sub("\ufffd", data)
    return html.unescape(_LEADING_ZEROS.sub(r"&#\g<1>0", data))


def _cut(text: str, start: int, stop: int) -> int:
    """Where the piece of data from ``start`` ends: at most ``SLICE_BYTES`` on, but never inside
    a character reference (which holds no ``&`` after its first character)."""
    end = start + SLICE_BYTES
    if end >= stop:
        return stop
    last = text.rfind("&", start, end)
    if last > start:
        return last
    if last == start and (reference := _REFERENCE.match(text, start, stop)) is not None:
        return max(end, reference.end())
    return end


class Tokens:
    """The tokens of one text. Set ``foreign`` while inside ``svg`` or ``math``, where a tag
    ending ``/>`` is complete and opens no raw text."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.foreign = False

    def _pieces(self, kind: int, start: int, stop: int) -> Iterator[Token]:
        while start < stop:
            end = _cut(self.text, start, stop)
            yield Token(kind, start, end)
            start = end

    def _declaration_end(self, start: int) -> int:
        """The end of a comment or declaration at ``start``. The end of a comment is searched
        from two characters on, so ``<!-->`` and ``<!--->`` are whole comments."""
        closer = "-->" if self.text.startswith("<!--", start) else ">"
        found = self.text.find(closer, start + 2)
        return len(self.text) if found < 0 else found + len(closer)

    def __iter__(self) -> Iterator[Token]:
        text = self.text
        position = 0
        while position < len(text):
            markup = _MARKUP.search(text, position)
            stop = len(text) if markup is None else markup.start()
            if stop - position > SLICE_BYTES:
                yield from self._pieces(DATA, position, stop)
            elif stop > position:
                yield Token(DATA, position, stop)
            if markup is None:
                return
            closing = text[stop + 1] == "/"
            name = _NAME.match(text, stop + (2 if closing else 1))
            if name is None:
                position = self._declaration_end(stop)
                yield Token(SKIP, stop, position)
                continue
            rest = _TAG_REST.match(text, name.end())
            if rest is None:
                return
            position = rest.end()
            tag = name.group()
            if tag.isascii():  # only ASCII letters are folded
                tag = tag.lower()
            self_closing = text[position - 2] == "/"
            yield Token(END if closing else START, stop, position, tag, self_closing)
            if not closing and tag in RAW_TEXT and not (self.foreign and self_closing):
                end = None if tag == "plaintext" else _RAW_END[tag].search(text, position)
                after = len(text) if end is None else end.start()
                if end is None and tag not in _KEPT_UNCLOSED:
                    yield Token(UNCLOSED, position, position, tag)
                yield from self._pieces(RAW, position, after)
                position = after
