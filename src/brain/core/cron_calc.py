"""Five-field cron in UTC (spec D3): parsing, next and previous due time, longest gap. Pure.

A schedule is ``minute hour day-of-month month day-of-week`` (``0-59 0-23 1-31 1-12 0-7``, where
0 and 7 are Sunday). Each field is a comma-separated list of ``*``, ``n``, ``a-b``, ``*/s`` or
``a-b/s``. As in Vixie cron, when both day fields are restricted a day matches if either does; a
field that begins with ``*`` leaves the other alone. Names, ``@daily`` and the like, ``a/s`` and
``L``/``W``/``#`` are refused: a schedule is either understood exactly or it is
:class:`InvalidCron` (fixed text, never the expression). A schedule that can never be due
(``0 0 30 2 *``) is refused too.

Every time is a ``datetime`` exactly, timezone-aware, and every result is a new UTC ``datetime``
with ``tzinfo`` ``timezone.utc`` on a whole minute. Seconds of the argument are ignored: the
next time is strictly after ``t``, the previous is at or before it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
from itertools import pairwise

from brain.core.utc_times import to_utc

MAX_EXPRESSION_CHARS = 256
SEARCH_YEARS = 10  # Feb 29 recurs within 8 years at the longest (2096 to 2104)
_MINUTE = timedelta(minutes=1)
_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_DAYS_IN_MONTH = (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # February: a leap year's
_PART = re.compile(r"(?:\*|([0-9]{1,2})(?:-([0-9]{1,2}))?)(?:/([0-9]{1,3}))?")
_SEPARATOR = re.compile(r"[ \t]+")


class InvalidCron(ValueError):
    """The expression is not a schedule this module understands. The text is fixed."""


@dataclass(frozen=True)
class CronSchedule:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]  # 0 to 6, Sunday is 0
    days_star: bool
    weekdays_star: bool

    def day_matches(self, moment: datetime) -> bool:
        in_days = moment.day in self.days
        in_weekdays = (moment.weekday() + 1) % 7 in self.weekdays  # Python: Monday is 0
        if self.days_star or self.weekdays_star:
            return in_days and in_weekdays
        return in_days or in_weekdays


def _field(text: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        found = _PART.fullmatch(part)
        if found is None:
            raise InvalidCron("the schedule is not a valid five-field cron expression")
        first, last, step_text = found.groups()
        step = 1 if step_text is None else int(step_text)
        if step < 1:
            raise InvalidCron("a cron step must be at least 1")
        if first is None:
            start, end = low, high
        else:
            start = int(first)
            end = int(last) if last is not None else start
            if last is None and step_text is not None:
                raise InvalidCron("a cron step needs * or a range")
        if not (low <= start <= end <= high):
            raise InvalidCron("a cron value is out of range")
        values.update(range(start, end + 1, step))
    return frozenset(values)


def _possible(schedule: CronSchedule) -> bool:
    """True when some month and day of the schedule exist on the calendar (February 29 counts)."""
    if not schedule.days_star and not schedule.weekdays_star:
        return True  # either day field is enough
    if schedule.weekdays_star and not schedule.days_star:
        return any(
            day <= _DAYS_IN_MONTH[month - 1] for month in schedule.months for day in schedule.days
        )
    return True


def parse(expression: str) -> CronSchedule:
    """The schedule for ``expression``, or :class:`InvalidCron`."""
    if type(expression) is not str or not expression.isascii():
        raise InvalidCron("the schedule is not a valid five-field cron expression")
    return _parse(expression)


@lru_cache(maxsize=512)
def _parse(expression: str) -> CronSchedule:
    if len(expression) > MAX_EXPRESSION_CHARS:
        raise InvalidCron("the schedule is too long")
    fields = _SEPARATOR.split(expression.strip(" \t"))
    if len(fields) != 5:
        raise InvalidCron("the schedule is not a valid five-field cron expression")
    minutes, hours, days, months, weekdays = (
        _field(text, low, high) for text, (low, high) in zip(fields, _FIELD_RANGES, strict=True)
    )
    schedule = CronSchedule(
        minutes,
        hours,
        days,
        months,
        frozenset(value % 7 for value in weekdays),  # 7 is Sunday
        fields[2].startswith("*"),
        fields[4].startswith("*"),
    )
    if not _possible(schedule):
        raise InvalidCron("the schedule is never due")
    return schedule


def _utc(t: object) -> datetime:
    moment = to_utc(t)
    if moment is None:
        raise ValueError("t must be a timezone-aware datetime")
    return moment.replace(second=0, microsecond=0)


def _first_of_next_month(moment: datetime) -> datetime:
    year, month = (moment.year + 1, 1) if moment.month == 12 else (moment.year, moment.month + 1)
    return moment.replace(year=year, month=month, day=1, hour=0, minute=0)


def next_after(expression: str, t: datetime) -> datetime:
    """The first due time strictly after ``t`` (UTC, a whole minute)."""
    schedule = parse(expression)
    try:
        current = _utc(t) + _MINUTE
        last_year = current.year + SEARCH_YEARS
        while current.year <= last_year:
            if current.month not in schedule.months:
                current = _first_of_next_month(current)
            elif not schedule.day_matches(current):
                current = (current + timedelta(days=1)).replace(hour=0, minute=0)
            elif current.hour not in schedule.hours:
                current = (current + timedelta(hours=1)).replace(minute=0)
            elif current.minute not in schedule.minutes:
                current += _MINUTE
            else:
                return current
    except OverflowError:
        pass
    raise InvalidCron("the schedule has no next due time")


def previous_at_or_before(expression: str, t: datetime) -> datetime:
    """The latest due time at or before ``t`` (UTC, a whole minute)."""
    schedule = parse(expression)
    current = _utc(t)
    first_year = current.year - SEARCH_YEARS
    try:
        while current.year >= first_year:
            if current.month not in schedule.months:
                current = current.replace(day=1, hour=0, minute=0) - _MINUTE
            elif not schedule.day_matches(current):
                current = current.replace(hour=0, minute=0) - _MINUTE
            elif current.hour not in schedule.hours:
                current = current.replace(minute=0) - _MINUTE
            elif current.minute not in schedule.minutes:
                current -= _MINUTE
            else:
                return current
    except OverflowError:
        pass
    raise InvalidCron("the schedule has no earlier due time")


def longest_gap(expression: str, start: datetime, days: int = 366) -> timedelta:
    """The longest time from a due time in the ``days`` days from ``start`` to the next one, which
    may lie after the span.

    Computed from the matching days and the times of one day, so a minutely schedule costs no more
    than a yearly one. No due time in the span gives the whole span. ``InvalidCron`` of
    :func:`next_after` passes through.
    """
    schedule = parse(expression)
    first = _utc(start).replace(hour=0, minute=0)
    times = sorted(h * 60 + m for h in schedule.hours for m in schedule.minutes)
    matching = [
        first + timedelta(days=offset)
        for offset in range(days)
        if (day := first + timedelta(days=offset)).month in schedule.months
        and schedule.day_matches(day)
    ]
    if not matching:
        return timedelta(days=days)
    inner = max((b - a for a, b in pairwise(times)), default=0)
    longest = timedelta(minutes=inner)
    for earlier, later in pairwise(matching):
        across = (later - earlier) + timedelta(minutes=times[0] - times[-1])
        longest = max(longest, across)
    last = matching[-1] + timedelta(minutes=times[-1])
    return max(longest, next_after(expression, last) - last)


__all__ = [
    "CronSchedule",
    "InvalidCron",
    "longest_gap",
    "next_after",
    "parse",
    "previous_at_or_before",
]
