"""Who is an operator, and the fixed answers of the operator app (M12-1 decisions 2 and 3).

An operator is a caller for whom all of these hold, checked in this order:

1. ``brain.core.identity.authenticate`` returns a ``Caller`` for the single
   ``Authorization: Bearer <token>`` header, through the authenticator of the request's door;
2. its ``kind`` is exactly ``service`` (no user is ever an operator);
3. its ``identity`` is exactly one of ``BRAIN_OPERATOR_IDENTITIES``: compared by exact string
   equality, with no folding of case, whitespace or Unicode form; and it fits the door;
4. ``brain.core.service_identities.load`` finds it enabled, inside the scrape's snapshot.

Steps 1 to 3 are phase one (:func:`authenticate_operator`) and borrow no connection, so a user or
an unlisted service is refused without taking one from the operator pool. Step 4 is phase two
(:func:`confirm_operator`), on the snapshot's connection. With the list empty there is no operator.
The list is configuration only: never stored in the catalog, never writable through any route.

**Two doors** (``docs/work/M13-15.md`` decision 3). A request came over the network to the console's
routes or to ``/metrics`` (:data:`CONSOLE`), or a tool of the operator MCP server made it inside
this process (:data:`MCP`). :func:`door_of` reads that from a key of the scope that no request can
set. Each door has its own authenticator, and :data:`MCP_NAME` fits the door ``mcp`` alone, any
other name the door ``console`` alone, so neither token opens the other door.

Operator data is operator-wide: an operator sees every source's id, connector type and counts,
whatever the read entitlement of its service identity.

Answers: 401 ``invalid_credentials`` (with ``WWW-Authenticate: Bearer``) for every authentication
failure, 403 ``forbidden`` for an authenticated caller that is not an operator, 503
``unavailable`` for any failure while reading or rendering, and when nobody could judge the token
(``AuthenticationUndecided``), whatever the token is. Each status has one body and one header set,
all with ``Cache-Control: no-store``. Refusals are raised outside ``except`` blocks, ``from None``,
and logged with the door and a class name at most, never an exception's text or an identity.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Final

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import Scope

from brain.core import service_identities
from brain.core.asgi_call import OPERATOR_DOOR
from brain.core.identity import (
    AUTHENTICATION_TIMEOUT_SECONDS,
    AuthenticationUndecided,
    Caller,
    CallerAuthenticator,
    authenticate,
)
from brain.core.principals import own_principal
from brain.operations.read_snapshot import Connection

INVALID_CREDENTIALS: Final = "invalid_credentials"
FORBIDDEN: Final = "forbidden"
UNAVAILABLE: Final = "unavailable"
NO_STORE: Final = {"Cache-Control": "no-store"}
_DETAILS: Final = {401: INVALID_CREDENTIALS, 403: FORBIDDEN, 503: UNAVAILABLE}
_BEARER: Final = re.compile(r"[Bb][Ee][Aa][Rr][Ee][Rr] ([A-Za-z0-9._~+/-]+=*)")
SERVICE: Final = "service"
CONSOLE: Final = "console"
MCP: Final = "mcp"
MCP_NAME: Final = "operator-mcp"
"""The service identity of the operator MCP server, listed and enabled like any other."""

# Read at call time, so a test can shorten it.
authentication_timeout_seconds: float = AUTHENTICATION_TIMEOUT_SECONDS

_log = logging.getLogger("brain.operations.access")


class InvalidOperatorIdentities(ValueError):
    """``BRAIN_OPERATOR_IDENTITIES`` holds a value that is not a service name. Fixed text."""


def refusal(status: int) -> HTTPException:
    """The one fixed answer for ``status`` (401, 403 or 503), whatever the reason."""
    headers = {**NO_STORE, "WWW-Authenticate": "Bearer"} if status == 401 else dict(NO_STORE)
    return HTTPException(status, detail=_DETAILS[status], headers=headers)


def refused(status: int) -> JSONResponse:
    """:func:`refusal` as an answer, for what is outside the framework's own handling."""
    made = refusal(status)
    return JSONResponse({"detail": made.detail}, status, made.headers)


def door_of(scope: Scope) -> str:
    """The door through which the request came. A value that is none of the two is given as it is:
    no authenticator is for it and no name fits it."""
    return str(scope.get(OPERATOR_DOOR, CONSOLE))


def _refuse(status: int, door: str) -> HTTPException:
    """The fixed ``status`` of the check, logged with the door at which it was refused. The 503 for
    a token that nobody judged has this record too, not the warning of :func:`unavailable`, which
    would be one for each request of a flood."""
    _log.info("operator refused", extra={"fields": {"status": status, "door": door}})
    return refusal(status)


def _door_for(name: str) -> str:
    """The one door that the operator ``name`` fits."""
    return MCP if name == MCP_NAME else CONSOLE


def unavailable(error: str) -> HTTPException:
    """The fixed 503, logged with the class name of what failed only."""
    _log.warning("operator request unavailable", extra={"fields": {"error": error}})
    return refusal(503)


def operator_names(names: Iterable[object]) -> frozenset[str]:
    """The configured operator names, each a valid service name; raises with fixed text else."""
    checked: set[str] = set()
    for name in names:
        valid = True
        try:
            own_principal(SERVICE, name)  # type: ignore[arg-type]  # checked: exactly a str
        except Exception:
            valid = False
        if not valid or type(name) is not str:
            raise InvalidOperatorIdentities("an operator identity is not a valid service name")
        checked.add(name)
    return frozenset(checked)


def _token(values: list[str]) -> str | None:
    if len(values) != 1:
        return None
    match = _BEARER.fullmatch(values[0])
    return None if match is None else match.group(1)


async def _caller(authenticator: CallerAuthenticator | None, token: str) -> Caller | int:
    """The caller, or the status of the refusal: 503 when nobody has judged the token."""
    if authenticator is None:
        return 401
    try:
        return await authenticate(
            authenticator, token, timeout_seconds=authentication_timeout_seconds
        )
    except AuthenticationUndecided:
        return 503
    except Exception:
        return 401


async def authenticate_operator(
    authenticator: CallerAuthenticator | None,
    authorization: list[str],
    operators: frozenset[str],
    door: str,
) -> str:
    """Phase one: the name of a listed service caller that fits ``door``, whose ``authenticator``
    is given, or the fixed 401, 403 or 503. No connection."""
    token = _token(authorization)
    caller = 401 if token is None else await _caller(authenticator, token)
    if isinstance(caller, int):
        raise _refuse(caller, door) from None
    fits = door == _door_for(caller.identity)
    if caller.kind != SERVICE or caller.identity not in operators or not fits:
        raise _refuse(403, door) from None
    return caller.identity


async def confirm_operator(conn: Connection, name: str) -> None:
    """Phase two, inside the snapshot: the listed name is an enabled service identity, else the
    fixed 403 (unknown or disabled) or 503 (anything else failed)."""
    unknown = False
    error = ""
    try:
        await service_identities.load(conn, name)
        return
    except service_identities.UnknownServiceIdentity:
        unknown = True
    except Exception as exc:
        error = type(exc).__name__
    if unknown:
        raise _refuse(403, _door_for(name)) from None
    raise unavailable(error) from None
