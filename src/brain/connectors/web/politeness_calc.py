"""Politeness arithmetic: intervals, back-off and ``Retry-After`` (pure; criterion 8 of M04-3).

``interval`` is the minimum time between two requests to one host, ``backoff`` the wait after the
``n``-th consecutive back-off event, and ``retry_after`` reads one ``Retry-After`` header value as
either delta-seconds (1 to 10 ASCII digits) or an IMF-fixdate exactly as in RFC 9110 section 5.6.7
(``Sun, 06 Nov 1994 08:49:37 GMT``, day name consistent with the date). The obsolete date forms, a
sign, a fraction, inner spaces or a second value give ``None``. A date in the past gives 0.
"""

from __future__ import annotations

from datetime import UTC, datetime

from brain.core import connector_api

MAX_BACKOFF_SECONDS = 300
MAX_RETRY_AFTER_SECONDS = 300
MAX_ATTEMPTS = 3
MAX_CONSECUTIVE_BACKOFFS = 5
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DIGITS = frozenset("0123456789")


def interval(min_delay: float, crawl_delay: float, max_crawl_delay: float) -> float:
    """The seconds between the end of one request to a host and the start of the next."""
    return max(min_delay, min(crawl_delay, max_crawl_delay))


def backoff(delay: float, events: int) -> float:
    """The wait after the ``events``-th (1 or more) consecutive back-off event: ``max(delay, 1)``
    doubled for each earlier event, at most ``MAX_BACKOFF_SECONDS``."""
    if type(events) is not int or events < 1:
        raise connector_api.InvalidValue("events must be an int of at least 1")
    return float(min(MAX_BACKOFF_SECONDS, max(delay, 1) * 2 ** min(events - 1, 30)))


def _digits(text: str, size: int) -> int | None:
    if len(text) != size or not set(text) <= _DIGITS:
        return None
    return int(text)


def _fixdate(value: str) -> datetime | None:
    if len(value) != 29 or value[3:5] != ", " or value[7] != " " or value[11] != " ":
        return None
    if value[16] != " " or value[19] != ":" or value[22] != ":" or value[25:] != " GMT":
        return None
    numbers = (
        _digits(value[12:16], 4),
        _digits(value[5:7], 2),
        _digits(value[17:19], 2),
        _digits(value[20:22], 2),
        _digits(value[23:25], 2),
    )
    if value[:3] not in _DAYS or value[8:11] not in _MONTHS or None in numbers:
        return None
    year, day, hour, minute, second = (n or 0 for n in numbers)
    try:
        moment = datetime(
            year, _MONTHS.index(value[8:11]) + 1, day, hour, minute, second, tzinfo=UTC
        )
    except ValueError:
        return None
    return moment if _DAYS[moment.weekday()] == value[:3] else None


def retry_after(value: str, now: datetime) -> float | None:
    """The seconds a ``Retry-After`` value asks for, or ``None`` when it is not a valid value."""
    if type(value) is not str:
        raise connector_api.InvalidValue("value must be a string")
    if now.tzinfo is None:
        raise connector_api.InvalidValue("now must be timezone-aware")
    if 1 <= len(value) <= 10 and set(value) <= _DIGITS:
        return float(int(value))
    moment = _fixdate(value)
    if moment is None:
        return None
    return max(0.0, (moment - now).total_seconds())
