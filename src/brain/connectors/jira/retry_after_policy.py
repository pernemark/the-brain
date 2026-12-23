"""Reads ``Retry-After`` of a rate-limited response (``docs/work/M06-10.md`` decision 4). Pure.

The header is given exactly once, as 1 to 10 ASCII digits (seconds) or as an IMF-fixdate of
RFC 9110 with the right day name. Anything else, a repeated header and the obsolete date forms
included, is None: the source gave no time.

A date is compared with the response's own ``Date`` when that is valid, and else with the
connector's clock: when the source's clock is wrong, both of its dates are wrong alike. The result
is whole seconds, rounded up; a date in the past gives 0.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

_SECONDS = re.compile(r"[0-9]{1,10}")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_FIXDATE = re.compile(
    rf"({'|'.join(_DAYS)}), ([0-9]{{2}}) ({'|'.join(_MONTHS)}) ([0-9]{{4}}) "
    r"([0-9]{2}):([0-9]{2}):([0-9]{2}) GMT"
)


def _date(values: Sequence[str]) -> datetime | None:
    """The one IMF-fixdate of ``values``, or None."""
    found = _FIXDATE.fullmatch(values[0]) if len(values) == 1 else None
    if found is None:
        return None
    day, month, year = int(found[2]), _MONTHS.index(found[3]) + 1, int(found[4])
    try:
        date = datetime(year, month, day, int(found[5]), int(found[6]), int(found[7]), tzinfo=UTC)
    except ValueError:  # no such day or time
        return None
    return date if _DAYS[date.weekday()] == found[1] else None


def retry_after(values: Sequence[str], dates: Sequence[str], now: datetime) -> int | None:
    """The seconds to wait that ``values``, every ``Retry-After`` of a response, ask for.

    ``dates`` is every ``Date`` of the same response, and ``now`` the connector's clock."""
    if len(values) != 1:
        return None
    if _SECONDS.fullmatch(values[0]) is not None:
        return int(values[0])
    until = _date(values)
    if until is None:
        return None
    ahead = until - (_date(dates) or now)
    return max(-(-ahead // timedelta(seconds=1)), 0)
