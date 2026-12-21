"""Names, paths and titles of share entries (pure; ``docs/work/M04-6.md`` decision 8, criteria 6
and 14; ``docs/work/README.md`` "Connector items" rules 1, 11, 16 and 18).

The reversible escape, per raw name (one path segment):

1. every ``%`` becomes ``%25``;
2. if the result holds no ``/`` and, alone as a path, passes the contract (``ItemRef("x",
   segment)`` constructs), it is the segment (a listed name never holds ``/``; one that does, only
   ever a decoded one, stays one escaped segment so the path never gains a level);
3. otherwise every code point of the raw name outside ``[A-Za-z0-9_-]`` is escaped: ``%HH`` for
   U+0000 to U+007F, ``%uHHHH`` for U+0080 to U+FFFF (lone surrogates included, so a byte that is
   not UTF-8, listed as U+DC80 to U+DCFF, survives), ``%UHHHHHH`` above; upper-case hex, the
   shortest form only.

:func:`decode` refuses anything :func:`encode` would not produce (the round trip must give the
input back), so ``decode(encode(x)) == x`` and two raw names never share a segment. No entry is
skipped for its name; names are never case-folded or normalised.

A title is the raw name with every NUL, lone surrogate, other control character (``Cc``) and
bidirectional control replaced by U+FFFD, cut to ``MAX_TITLE_BYTES`` at a character boundary, and
then checked with the contract's own ``text_ok`` (never a copy); one it still refuses becomes a
single U+FFFD.
"""

from __future__ import annotations

import unicodedata

from brain.core import connector_api

PLAIN = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
HEX = frozenset("0123456789ABCDEF")
REPLACEMENT = "\ufffd"
BIDI_CONTROLS = frozenset(
    "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
)
# Fixed-width forms of the escape: marker, number of hex digits.
_WIDTHS = {"u": 4, "U": 6}


def _segment_ok(segment: str) -> bool:
    try:
        connector_api.ItemRef("x", segment)
    except connector_api.InvalidValue:
        return False
    return True


def _escape_char(char: str) -> str:
    if char in PLAIN:
        return char
    code = ord(char)
    if code <= 0x7F:
        return f"%{code:02X}"
    if code <= 0xFFFF:
        return f"%u{code:04X}"
    return f"%U{code:06X}"


def encode(name: str) -> str:
    """The path segment of the raw name ``name`` (never empty for a non-empty name)."""
    kept = name.replace("%", "%25")
    if "/" not in kept and _segment_ok(kept):
        return kept
    return "".join(_escape_char(char) for char in name)


def _unescape(segment: str) -> str | None:
    out: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char != "%":
            out.append(char)
            index += 1
            continue
        marker = segment[index + 1 : index + 2]
        width = _WIDTHS.get(marker, 0)
        start = index + 1 + (1 if width else 0)
        digits = segment[start : start + (width or 2)]
        if len(digits) != (width or 2) or not set(digits) <= HEX:
            return None
        if int(digits, 16) > 0x10FFFF:
            return None
        out.append(chr(int(digits, 16)))
        index = start + len(digits)
    return "".join(out)


def decode(segment: str) -> str | None:
    """The raw name ``segment`` was encoded from, or None if :func:`encode` never gives it."""
    if type(segment) is not str or not segment:
        return None
    name = _unescape(segment)
    if not name or encode(name) != segment:
        return None
    return name


def join(segments: tuple[str, ...]) -> str | None:
    """The item path of escaped segments, or None if the contract refuses it."""
    path = "/".join(segments)
    if not segments or not connector_api.text_ok(path, connector_api.MAX_PATH_BYTES):
        return None
    return path if _segment_ok(path) else None


def _clean(char: str) -> str:
    if unicodedata.category(char) in ("Cc", "Cs") or char in BIDI_CONTROLS:
        return REPLACEMENT
    return char


def title(name: str) -> str:
    """The display title of the raw name ``name`` (rule 18), never the escaped segment."""
    cleaned = "".join(_clean(char) for char in name)
    encoded = cleaned.encode("utf-8")
    if len(encoded) > connector_api.MAX_TITLE_BYTES:
        cleaned = encoded[: connector_api.MAX_TITLE_BYTES].decode("utf-8", "ignore")
    if not connector_api.text_ok(cleaned, connector_api.MAX_TITLE_BYTES):
        return REPLACEMENT
    return cleaned
