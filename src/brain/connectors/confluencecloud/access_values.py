"""The exact-type and exact-time checks of single values (M06-14 criterion 2).

``type(x) is str``, ``is bool``, ``tuple`` or ``list``, never a subclass; times as "Connector items"
rule 14. A value that does not fit raises :class:`PermissionUnknown` with fixed text.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from brain.connectors.confluencecloud.access_model import unknown

_DAY = timedelta(days=1)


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


def items(value: object) -> tuple[object, ...]:
    if type(value) is not tuple and type(value) is not list:
        raise unknown("a collection of the permission input is not exactly a tuple or list")
    return tuple(value)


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
    if result > datetime.now(UTC):
        raise unknown("a read time of the permission input is in the future")
    return result
