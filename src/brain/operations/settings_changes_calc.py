"""What an ``edit`` changes, line by line, for the person who confirms it (``docs/work/M13-25.md``
decision 3). Pure, no I/O.

Both settings are in the form that the page sees (``console_settings_policy.shown_settings``), so
what the page hides is hidden here too. ``where`` is written as in ``review``. Objects are compared
key by key, and two values are the same when their JSON is: ``true``, ``1`` and ``1.0`` are not.

**Lists.** The equal beginning and the equal end are left out, and what lies between is compared by
its place: so one entry that was put in at the front is one change, not one for each that follows.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from brain.operations.settings_review_policy import SETTINGS

ADDED: Final = "added"
REMOVED: Final = "removed"
CHANGED: Final = "changed"
MAX_CHANGES: Final = 200
MAX_WHERE: Final = 512
SCHEDULE: Final = "schedule"
RECONCILE_SCHEDULE: Final = "reconcile_schedule"


@dataclass
class _Found:
    """The first :data:`MAX_CHANGES`, and how many there are beyond them."""

    changes: list[dict[str, Any]] = field(default_factory=list)
    more: int = 0

    def add(self, where: str, kind: str, before: Any, after: Any) -> None:
        if len(self.changes) == MAX_CHANGES:
            self.more += 1
            return
        self.changes.append(
            {"where": where[:MAX_WHERE], "kind": kind, "before": before, "after": after}
        )


def _same(one: Any, other: Any) -> bool:
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def _objects(found: _Found, before: Mapping[str, Any], after: Mapping[str, Any], at: str) -> None:
    for key in sorted(before.keys() | after.keys()):
        where = f"{at}.{key}"
        if key not in before:
            found.add(where, ADDED, None, after[key])
        elif key not in after:
            found.add(where, REMOVED, before[key], None)
        else:
            _values(found, before[key], after[key], where)


def _lists(found: _Found, before: list[Any], after: list[Any], at: str) -> None:
    one, other = [_text(each) for each in before], [_text(each) for each in after]
    shorter = min(len(one), len(other))
    start = 0
    while start < shorter and one[start] == other[start]:
        start += 1
    end = 0
    while end < shorter - start and one[-1 - end] == other[-1 - end]:
        end += 1
    old, new = before[start : len(before) - end], after[start : len(after) - end]
    for place in range(max(len(old), len(new))):
        where = f"{at}[{start + place}]"
        if place >= len(old):
            found.add(where, ADDED, None, new[place])
        elif place >= len(new):
            found.add(where, REMOVED, old[place], None)
        else:
            _values(found, old[place], new[place], where)


def _text(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _values(found: _Found, before: Any, after: Any, at: str) -> None:
    if _same(before, after):
        return
    if isinstance(before, dict) and isinstance(after, dict):
        _objects(found, before, after, at)
    elif isinstance(before, list) and isinstance(after, list):
        _lists(found, before, after, at)
    else:
        found.add(at, CHANGED, before, after)


def changes(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    schedules: tuple[str | None, str | None],
    proposed_schedules: tuple[str | None, str | None],
) -> tuple[list[dict[str, Any]], int]:
    """What differs, the settings first, and the number of changes beyond the
    :data:`MAX_CHANGES`. Each pair of schedules is ``schedule`` and ``reconcile_schedule``."""
    found = _Found()
    _objects(found, before, after, SETTINGS)
    for where, one, other in zip(
        (SCHEDULE, RECONCILE_SCHEDULE), schedules, proposed_schedules, strict=True
    ):
        _values(found, one, other, where)
    return found.changes, found.more
