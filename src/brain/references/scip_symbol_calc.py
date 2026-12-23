"""SCIP symbols and ranges, pure (M09-7): which symbols are kept and which line a range is.

A symbol is the string of the index, kept as written. Only global symbols are kept: a local
symbol means something inside one document and a malformed one means nothing (spec D5, D11).
"""

from __future__ import annotations

from brain.core.text_policy import MAX_KEY_BYTES
from brain.extraction.anchors import MAX_LINE
from brain.references.reference import CONTROL_CHARS

MAX_SYMBOL_BYTES = MAX_KEY_BYTES - len("scip:")
_INT32_MAX = (1 << 31) - 1
_LOCAL = "local "


def _part_end(symbol: str, start: int) -> int | None:
    """The offset of the single space that ends the part starting at ``start``; two spaces
    are an escaped space inside the part."""
    position = start
    while True:
        found = symbol.find(" ", position)
        if found < 0:
            return None
        if symbol.startswith("  ", found):
            position = found + 2
            continue
        return found


def classify_symbol(raw: bytes) -> tuple[str | None, str | None]:
    """``(symbol, None)`` for a kept symbol, else ``(None, reason)``: ``local``, ``too_long``
    or ``symbol``."""
    if len(raw) > MAX_SYMBOL_BYTES:
        return None, "too_long"
    try:
        symbol = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "symbol"
    if symbol.startswith(_LOCAL) and len(symbol) > len(_LOCAL):
        return None, "local"
    if symbol == "" or CONTROL_CHARS.search(symbol) is not None:
        return None, "symbol"
    position = 0
    for _ in range(4):
        end = _part_end(symbol, position)
        if end is None or end == position:
            return None, "symbol"
        position = end + 1
    return (symbol, None) if position < len(symbol) else (None, "symbol")


def line_span(values: tuple[int, ...] | None) -> tuple[int, int] | None:
    """The 1-based first and last line of a SCIP range (``[line, start, end]`` or ``[start
    line, start, end line, end]``, zero-based), or ``None`` when it is not valid. A value is
    an ``int32``: a negative one arrives as a number over ``2**63``."""
    if values is None or len(values) not in (3, 4):
        return None
    if any(value > _INT32_MAX for value in values):
        return None
    if len(values) == 3:
        first = last = values[0]
        if values[2] < values[1]:
            return None
    else:
        first, last = values[0], values[2]
        if last < first or (last == first and values[3] < values[1]):
            return None
    return (first + 1, last + 1) if last < MAX_LINE else None
