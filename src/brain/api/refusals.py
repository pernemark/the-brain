"""The fixed refusals of a run (spec 5 "Read API", D5): one body and one header set per answer.

Every refusal is an ``HTTPException`` with a fixed detail, whatever the reason behind it, so a
caller can never tell two reasons for the same answer apart, and nothing of the request is echoed.
The caller raises it outside any ``except`` block with ``from None``, so it carries no
``__cause__`` or ``__context__``.

- 401 ``invalid_credentials`` (also ``WWW-Authenticate: Bearer``): no, malformed or refused
  credentials.
- 400 ``invalid_sources``: a malformed ``X-Brain-Sources``.
- 400 ``invalid_request``: a request parameter that does not validate (never FastAPI's 422, which
  echoes the input).
- 403 ``forbidden``: an unknown or disabled service identity.
- 404 ``not_found``: every invisible or missing item, and a path id that does not parse.
- 503 ``unavailable``: anything that failed during the run.

Every refusal carries ``Cache-Control: no-store``.
"""

from __future__ import annotations

from typing import Final

from fastapi import HTTPException

INVALID_CREDENTIALS: Final = "invalid_credentials"
FORBIDDEN: Final = "forbidden"
UNAVAILABLE: Final = "unavailable"
INVALID_SOURCES: Final = "invalid_sources"
NOT_FOUND: Final = "not_found"
INVALID_REQUEST: Final = "invalid_request"

NO_STORE: Final = "no-store"
_COMMON: Final = {"Cache-Control": NO_STORE}
_HEADERS: Final = {
    401: {"WWW-Authenticate": "Bearer"},
}
_DETAILS: Final = {
    401: INVALID_CREDENTIALS,
    403: FORBIDDEN,
    400: INVALID_SOURCES,
    404: NOT_FOUND,
    503: UNAVAILABLE,
}


def _fixed(status: int, detail: str) -> HTTPException:
    return HTTPException(status, detail=detail, headers={**_COMMON, **_HEADERS.get(status, {})})


def refusal(status: int) -> HTTPException:
    """The one fixed answer for ``status``: same body and headers whatever the reason."""
    return _fixed(status, _DETAILS[status])


def not_found() -> HTTPException:
    """The one answer for an item that is invisible, missing or named by an unparsable id."""
    return refusal(404)


def invalid_request() -> HTTPException:
    """The one answer for request parameters that do not validate. Echoes nothing."""
    return _fixed(400, INVALID_REQUEST)
