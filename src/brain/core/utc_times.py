"""Timestamps that cross a trust boundary, normalised to a plain stdlib UTC ``datetime`` (pure).

A ``datetime`` from a connector or an identity adapter carries a ``tzinfo`` object, and a
``tzinfo`` subclass is code: its ``utcoffset`` may raise later with a value in its text, or return
a different offset each call (shifting the time after it was checked). So only a ``datetime`` of
exactly that type, whose ``tzinfo`` is exactly a stdlib ``timezone`` or ``ZoneInfo``, is accepted,
and the core keeps a new ``datetime`` built from its UTC fields with ``timezone.utc``. Nothing is
ever called on a ``tzinfo`` of another type, and the given ``tzinfo`` is never kept.
"""

from __future__ import annotations

from datetime import UTC, datetime, timezone
from zoneinfo import ZoneInfo

STDLIB_TZINFO = (timezone, ZoneInfo)


def to_utc(value: object) -> datetime | None:
    """``value`` as a new UTC ``datetime`` with ``timezone.utc``, or None if it is not exactly a
    ``datetime`` with a stdlib ``tzinfo`` and an offset."""
    if type(value) is not datetime or type(value.tzinfo) not in STDLIB_TZINFO:
        return None
    offset = value.utcoffset()  # a stdlib tzinfo: deterministic, never raises a foreign error
    if offset is None:
        return None
    try:
        naive_utc = value.replace(tzinfo=None) - offset
    except OverflowError:  # a time at the edge of the range has no UTC form
        return None
    return naive_utc.replace(tzinfo=UTC)
