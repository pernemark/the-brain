"""Pure text rules of ``python -m brain.operations.retire`` (M12-5 decisions 3 to 5): escaping and
the two output forms. No I/O.

Collection names and external ids come from connectors and are untrusted (spec D11): in the line
form, nothing in them can move the cursor, start a new line, forge a field or reorder text.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

# Inclusive ranges of the code points that are never printed raw.
ESCAPED_RANGES: tuple[tuple[int, int], ...] = (
    (0x00, 0x1F),  # C0 controls, TAB, LF and CR included
    (0x7F, 0x9F),  # DEL and the C1 controls
    (0x061C, 0x061C),  # bidirectional controls
    (0x200B, 0x200F),  # invisible characters and bidirectional marks
    (0x2028, 0x202E),  # line and paragraph separators, bidirectional embeddings and overrides
    (0x2060, 0x2060),
    (0x2066, 0x2069),  # bidirectional isolates
    (0xFEFF, 0xFEFF),
)
BACKSLASH = "\\"

Value = str | bool | None
Row = Mapping[str, Value]


def _escape_one(char: str) -> str:
    if char == BACKSLASH:
        return BACKSLASH * 2
    code = ord(char)
    if not any(low <= code <= high for low, high in ESCAPED_RANGES):
        return char
    return f"\\x{code:02x}" if code <= 0xFF else f"\\u{code:04x}"


def escape(text: str) -> str:
    """``text`` with the controls of :data:`ESCAPED_RANGES` and the backslash written out."""
    return "".join(_escape_one(char) for char in text)


def iso_utc(value: datetime | None) -> str | None:
    return None if value is None else value.astimezone(UTC).isoformat()


def _shown(value: Value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    return escape(value)


def _fields(row: Row) -> list[str]:
    return [f"{key}: {_shown(value)}" for key, value in row.items()]


def lines(row: Row) -> list[str]:
    """One ``key: value`` line per field."""
    return _fields(row)


def table(rows: Sequence[Row], next_id: str | None) -> list[str]:
    """One line per row, its fields separated by TAB (which no escaped value holds), then
    ``next:`` when a further page exists."""
    found = ["\t".join(_fields(row)) for row in rows]
    if next_id is not None:
        found.append(f"next: {escape(next_id)}")
    return found


def as_json(payload: Mapping[str, object]) -> str:
    """One JSON object on one line, ASCII only. ``json`` leaves DEL raw, so it is escaped here
    (it can only stand inside a string)."""
    return json.dumps(payload, ensure_ascii=True).replace("\x7f", "\\u007f")
