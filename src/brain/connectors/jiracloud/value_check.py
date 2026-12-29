"""Exact checks of single input values for the Jira Cloud mapping and parsers (M06-11).

"Connector items" rule 13: ``type(x) is str``, ``is bool``, exactly ``tuple`` or ``list``, never an
ABC or a subclass. Rule 14: a time is exactly ``datetime`` whose ``tzinfo`` is exactly ``timezone``
or ``ZoneInfo``, aware, not in the future, and is returned as a new stdlib UTC value. The package
reads no clock: "not in the future" is the contract's own check (``PermissionEvidence`` refuses a
future ``read_at``), applied to each time. Decision 14: no listing holds more than 100,000
entries. Every failure is :class:`PermissionUnknown` with fixed text that never holds input text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from brain.core.connector_api import InvalidValue, PermissionEvidence, PermissionUnknown

MAX_LISTING = 100_000
# The text Jira Cloud gives in place of an id it does not disclose: it names nobody.
NO_ID = "unknown"
_DAY = timedelta(days=1)


def unknown(message: str) -> PermissionUnknown:
    """A :class:`PermissionUnknown` with ``message``, which is always fixed text."""
    return PermissionUnknown(message)


def text(value: object) -> str:
    if type(value) is not str:
        raise unknown("a text field of the permission input is not exactly a string")
    return value


def optional_text(value: object) -> str | None:
    return None if value is None else text(value)


def flag(value: object) -> bool:
    if type(value) is not bool:
        raise unknown("a flag of the permission input is not exactly a bool")
    return value


def optional_flag(value: object) -> bool | None:
    return None if value is None else flag(value)


def items(value: object) -> tuple[object, ...]:
    if type(value) is not tuple and type(value) is not list:
        raise unknown("a collection of the permission input is not exactly a tuple or list")
    if len(value) > MAX_LISTING:
        raise unknown("a listing of the permission input has more than 100,000 entries")
    return tuple(value)


def usable(ident: str | None) -> bool:
    """Whether ``ident`` can name a user, group or application (never empty, never ``unknown``)."""
    return ident is not None and ident != "" and ident != NO_ID


def of_type[T](value: object, cls: type[T]) -> T:
    if type(value) is not cls:
        raise unknown("a value of the permission input has the wrong type")
    return value


def utc_time(value: object) -> datetime:
    """A new stdlib UTC datetime for an exact, aware, past ``value``."""
    if type(value) is not datetime:
        raise unknown("a read time of the permission input is not exactly a datetime")
    zone = value.tzinfo
    if type(zone) is not timezone and type(zone) is not ZoneInfo:
        raise unknown("a read time of the permission input is naive or has a foreign time zone")
    offset = value.utcoffset()
    if type(offset) is not timedelta or abs(offset) >= _DAY:
        raise unknown("a read time of the permission input has no valid offset")
    moment = value.replace(tzinfo=None) - offset
    result = datetime(
        moment.year,
        moment.month,
        moment.day,
        moment.hour,
        moment.minute,
        moment.second,
        moment.microsecond,
        tzinfo=UTC,
    )
    return _not_future(result)


def _not_future(moment: datetime) -> datetime:
    try:
        PermissionEvidence(frozenset(), moment)
    except InvalidValue:
        future = True
    else:
        future = False
    if future:  # raised outside the handler: nothing is chained
        raise unknown("a read time of the permission input is in the future")
    return moment


class Quiet:
    """A base whose ``repr`` and ``str`` name the class only, never a field's text."""

    __slots__ = ()

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"
