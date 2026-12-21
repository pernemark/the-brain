"""The fixed refusals of a run (spec 5 "Read API", D5): one body and one header set per status.

Every refusal is an ``HTTPException`` with a fixed detail, whatever the reason behind it, so a
caller can never tell two reasons for the same status apart. The caller raises it outside any
``except`` block with ``from None``, so it carries no ``__cause__`` or ``__context__``.
"""

from __future__ import annotations

from typing import Final

from fastapi import HTTPException

INVALID_CREDENTIALS: Final = "invalid_credentials"
FORBIDDEN: Final = "forbidden"
UNAVAILABLE: Final = "unavailable"
INVALID_SOURCES: Final = "invalid_sources"

_HEADERS: Final = {
    401: {"WWW-Authenticate": "Bearer"},
}
_DETAILS: Final = {401: INVALID_CREDENTIALS, 403: FORBIDDEN, 400: INVALID_SOURCES, 503: UNAVAILABLE}


def refusal(status: int) -> HTTPException:
    """The one fixed answer for ``status``: same body and headers whatever the reason."""
    headers = _HEADERS.get(status)
    return HTTPException(
        status, detail=_DETAILS[status], headers=None if headers is None else dict(headers)
    )
