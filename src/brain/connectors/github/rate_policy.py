"""Rate-limit waits of the GitHub REST client (``docs/work/M05-2.md`` decision 10). Pure: no I/O.

The clock is the platform's, passed in (``now``, seconds since the epoch).

- With ``x-ratelimit-remaining: 0`` and an ``x-ratelimit-reset``, the wait is the reset minus
  now (never below zero, rounded up to a whole second), plus one second.
- Otherwise it is ``retry-after`` when present, otherwise :data:`DEFAULT_WAIT` seconds.
- A header value is plain decimal, no sign, at most 12 digits; any other value counts as absent.

A wait of at most :data:`MAX_WAIT_SECONDS` is slept, at most :data:`MAX_WAITS` times per client
call. A longer wait, or one more, is given up: the client raises the contract's ``RateLimited`` with
the wait (capped at a day), and the job that met it runs again after that (``docs/work/M05-21.md``).
"""

from __future__ import annotations

import re

MAX_WAIT_SECONDS = 60
MAX_WAITS = 3
DEFAULT_WAIT = 60
MAX_RETRY_AFTER = 86_400
_DECIMAL = re.compile(r"[0-9]{1,12}")


def seconds(value: str | None) -> int | None:
    """``value`` as a whole number, or None when absent or not plain decimal of 12 digits."""
    if type(value) is not str or _DECIMAL.fullmatch(value) is None:
        return None
    return int(value)


def wait_seconds(
    *, remaining: str | None, reset: str | None, retry_after: str | None, now: float
) -> int:
    """The wait the response asks for, in whole seconds (module docstring)."""
    reset_at = seconds(reset)
    if seconds(remaining) == 0 and reset_at is not None:
        ahead = reset_at - now
        return (int(-(-ahead // 1)) if ahead > 0 else 0) + 1
    asked = seconds(retry_after)
    return DEFAULT_WAIT if asked is None else asked


def may_sleep(wait: int, waits_so_far: int) -> bool:
    """The client may sleep ``wait`` seconds and repeat the request."""
    return 0 <= wait <= MAX_WAIT_SECONDS and waits_so_far < MAX_WAITS


def retry_after(wait: int) -> int:
    """The ``RateLimited.retry_after`` for ``wait``: within 0 and a day."""
    return min(max(wait, 0), MAX_RETRY_AFTER)
