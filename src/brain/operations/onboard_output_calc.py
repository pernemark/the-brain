"""The ``key: value`` lines of ``python -m brain.worker.onboard`` (``docs/work/M12-8.md`` decision
12). Pure. ``--json`` prints the same fields with ``retire_calc.as_json``.

One line per scalar and per entry of a list; a table is ``key=value`` pairs on one line. Every
text is escaped (``retire_calc.escape``), so a name cannot start a line or move the cursor.
"""

from __future__ import annotations

from collections.abc import Mapping

from brain.operations.retire_calc import escape

NOTHING = "-"


def _shown(value: object) -> str:
    if value is None or value == {} or value == []:
        return NOTHING
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Mapping):
        return " ".join(f"{escape(str(key))}={_shown(inner)}" for key, inner in value.items())
    if isinstance(value, list):
        return ",".join(_shown(inner) for inner in value)
    return escape(str(value))


def text_lines(fields: Mapping[str, object]) -> list[str]:
    """The lines of one result, in the order of its fields."""
    found: list[str] = []
    for key, value in fields.items():
        entries = value if isinstance(value, list) and value else [value]
        found.extend(f"{key}: {_shown(entry)}" for entry in entries)
    return found
