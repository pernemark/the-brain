"""The wait a rate-limited Confluence Cloud answer asks for (M06-9 decisions 2 and 4). Pure.

The rules of ``brain.connectors.confluence.retry_after_policy``, copied. No header that begins
with ``X-RateLimit-``, ``RateLimit-`` or ``Beta-`` is read.

``Retry-After`` counts only when the answer has exactly one, and it is either 1 to 10 ASCII digits
(seconds) or an IMF-fixdate of RFC 9110 with the right day name. Anything else, an obsolete date
form or a repeated header included, is None: no wait is guessed.

A date is compared with the answer's own ``Date`` when that is one valid IMF-fixdate, otherwise with
the connector's clock: the source's clock may be wrong, and then both its dates are. The result is
rounded up to a whole second; a date in the past gives 0.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

MAX_WAIT_SECONDS = 60
MAX_WAITS = 3  # in one contract call
_SECONDS = re.compile(r"[0-9]{1,10}")
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_DATE = re.compile(
    rf"({'|'.join(_DAYS)}), ([0-9]{{2}}) ({'|'.join(_MONTHS)}) ([0-9]{{4}})"
    r" ([0-9]{2}):([0-9]{2}):([0-9]{2}) GMT"
)


def _date(value: str) -> datetime | None:
    found = _DATE.fullmatch(value)
    if found is None:
        return None
    day_name, day, month, year, *clock = found.groups()
    hour, minute, second = map(int, clock)
    try:
        date = datetime(
            int(year), _MONTHS.index(month) + 1, int(day), hour, minute, second, tzinfo=UTC
        )
    except ValueError:
        return None
    return date if _DAYS[date.weekday()] == day_name else None


def retry_after(values: tuple[str, ...], dates: tuple[str, ...], at: datetime) -> int | None:
    """The whole seconds to wait, or None. ``values`` and ``dates`` are every ``Retry-After`` and
    ``Date`` of the answer; ``now`` is the connector's clock."""
    if len(values) != 1:
        return None
    if _SECONDS.fullmatch(values[0]) is not None:
        return int(values[0])
    until = _date(values[0])
    if until is None:
        return None
    sent = _date(dates[0]) if len(dates) == 1 else None
    ahead = until - (at if sent is None else sent)
    return max(-(-ahead // timedelta(seconds=1)), 0)


def sleep_seconds(wait: int | None, waits: int) -> int | None:
    """The seconds to sleep before the request is sent again, or None when the call ends at the
    limit. ``waits`` is how often this contract call has slept already."""
    if wait is None or wait > MAX_WAIT_SECONDS or waits >= MAX_WAITS:
        return None
    return max(wait, 1)
