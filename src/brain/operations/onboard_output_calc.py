"""The ``key: value`` lines of ``python -m brain.worker.onboard`` (``docs/work/M12-8.md`` decision
12). Pure. ``--json`` prints the same fields with ``retire_calc.as_json``.

One line per scalar and per entry of a list; a table is ``key=value`` pairs on one line. Every
text is escaped (``retire_calc.escape``), so a name cannot start a line or move the cursor.

What a client wrote and no person has confirmed is not in that form, since a text could imitate
another key there: the settings are one line of ASCII JSON, and so are each schedule and each entry
of ``review`` (``docs/work/M13-28.md`` decision 2, ``docs/work/M13-17.md`` amendment 5).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from brain.operations.retire_calc import as_json, escape

NOTHING = "-"
SETTINGS = "settings"
REVIEW = "review"
SCHEDULES = ("schedule", "reconcile_schedule")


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


def _review_lines(review: Mapping[str, object]) -> list[str]:
    """A line for each entry, and one for each number of entries that were left out."""
    found: list[str] = []
    for key, value in review.items():
        shown = [_shown(value)]
        if isinstance(value, list):
            shown = [as_json(entry) for entry in value] or [NOTHING]
        found.extend(f"{REVIEW} {key}: {each}" for each in shown)
    return found


def text_lines(fields: Mapping[str, object]) -> list[str]:
    """The lines of one result, in the order of its fields."""
    found: list[str] = []
    for key, value in fields.items():
        if key == REVIEW and isinstance(value, Mapping):
            found.extend(_review_lines(value))
            continue
        if key in SCHEDULES or (key == SETTINGS and isinstance(value, Mapping)):
            written: Any = value  # a schedule is a JSON string, or null
            found.append(f"{key}: {as_json(written)}")
            continue
        entries = value if isinstance(value, list) and value else [value]
        found.extend(f"{key}: {_shown(entry)}" for entry in entries)
    return found
