"""The meaning of a GitHub REST status (``docs/work/M05-2.md`` decision 8). Pure: no I/O.

For the final response, after the fetch layer's redirects:

- 200: ``data``;
- 304: ``not_modified`` only to an object request that sent an ETag; any other 304 (every 304 to
  a listing request included) is ``error``;
- 401: ``auth`` (the client refreshes the credential once, then fails);
- 403 or 429 with ``x-ratelimit-remaining: 0`` or with a ``retry-after``, and 429 alone:
  ``rate_limited``;
- any other 403: ``denied``; 404 and 410: ``gone``;
- 500, 502, 503 and 504: ``transient``;
- every other status: ``error``.

A denial is never read as absence, and nothing but 200 is ever data.
"""

from __future__ import annotations

from typing import Literal

Outcome = Literal[
    "data", "not_modified", "auth", "rate_limited", "denied", "gone", "transient", "error"
]
TRANSIENT_STATUSES = frozenset({500, 502, 503, 504})
GONE_STATUSES = frozenset({404, 410})


def outcome(
    status: int, *, etag_sent: bool, remaining_zero: bool, retry_after_given: bool
) -> Outcome:
    """The meaning of ``status`` (module docstring). ``remaining_zero``: the response's
    ``x-ratelimit-remaining`` reads as 0; ``retry_after_given``: it has a ``retry-after``."""
    if status == 200:
        return "data"
    if status == 304:
        return "not_modified" if etag_sent else "error"
    if status == 401:
        return "auth"
    if status == 429 or (status == 403 and (remaining_zero or retry_after_given)):
        return "rate_limited"
    if status == 403:
        return "denied"
    if status in GONE_STATUSES:
        return "gone"
    if status in TRANSIENT_STATUSES:
        return "transient"
    return "error"
