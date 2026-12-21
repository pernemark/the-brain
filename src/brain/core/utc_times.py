"""Timestamps that cross a trust boundary, normalised to a plain stdlib UTC ``datetime`` (pure).

A ``datetime`` from a connector or an identity adapter carries a ``tzinfo`` object, and a
``tzinfo`` subclass is code: its ``utcoffset`` may raise later with a value in its text, or return
a different offset each call (shifting the time after it was checked). So only a ``datetime`` of
exactly that type, whose ``tzinfo`` is exactly a stdlib ``timezone`` or ``ZoneInfo``, is accepted,
and the core keeps a new ``datetime`` built from its UTC fields with ``timezone.utc``. The types are
compared by identity (``is``), never with ``in`` or ``==``: a ``tzinfo`` class whose metaclass
defines ``__eq__`` would otherwise pass as ``timezone``. Nothing is ever called on a ``tzinfo`` of
another type or on its class, and the given ``tzinfo`` is never kept.

A stdlib ``tzinfo`` can still fail: a ``ZoneInfo`` read from crafted TZif data (an offset of a day
or more) raises ``ValueError`` from ``utcoffset``. That, and a time at the edge of the range, give
None, never the error.
"""

from __future__ import annotations

from datetime import UTC, datetime, timezone
from zoneinfo import ZoneInfo

from brain.core.exact_types import is_exactly


def to_utc(value: object) -> datetime | None:
    """``value`` as a new UTC ``datetime`` with ``timezone.utc``, or None if it is not exactly a
    ``datetime`` with a stdlib ``tzinfo`` and an offset."""
    if type(value) is not datetime or not is_exactly(value.tzinfo, timezone, ZoneInfo):
        return None
    try:
        offset = value.utcoffset()  # stdlib code only; crafted TZif data can make it raise
        if offset is None:
            return None
        naive_utc = value.replace(tzinfo=None) - offset
    except (ValueError, OverflowError):  # a bad offset, or a time at the edge of the range
        return None
    return naive_utc.replace(tzinfo=UTC)
