"""Who is an operator, and the fixed answers of the operator app (M12-1 decisions 2 and 3).

An operator is a caller for whom all of these hold, checked in this order:

1. ``brain.core.identity.authenticate`` returns a ``Caller`` for the single
   ``Authorization: Bearer <token>`` header, through the deployment's authenticator;
2. its ``kind`` is exactly ``service`` (no user is ever an operator);
3. its ``identity`` is exactly one of ``BRAIN_OPERATOR_IDENTITIES``: compared by exact string
   equality, with no folding of case, whitespace or Unicode form;
4. ``brain.core.service_identities.load`` finds it enabled, inside the scrape's snapshot.

Steps 1 to 3 are phase one (:func:`authenticate_operator`) and borrow no connection, so a user or
an unlisted service is refused without taking one from the operator pool. Step 4 is phase two
(:func:`confirm_operator`), on the snapshot's connection. With the list empty there is no operator.
The list is configuration only: never stored in the catalog, never writable through any route.

Operator data is operator-wide: an operator sees every source's id, connector type and counts,
whatever the read entitlement of its service identity.

Answers: 401 ``invalid_credentials`` (with ``WWW-Authenticate: Bearer``) for every authentication
failure, 403 ``forbidden`` for an authenticated caller that is not an operator, 503
``unavailable`` for any failure while reading or rendering. Each status has one body and one
header set, all with ``Cache-Control: no-store``. Refusals are raised outside ``except`` blocks,
``from None``, and logged with a class name at most, never an exception's text or an identity.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from typing import Final

from fastapi import HTTPException

from brain.core import service_identities
from brain.core.identity import (
    AUTHENTICATION_TIMEOUT_SECONDS,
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

# Read at call time, so a test can shorten it.
authentication_timeout_seconds: float = AUTHENTICATION_TIMEOUT_SECONDS

_log = logging.getLogger("brain.operations.access")


class InvalidOperatorIdentities(ValueError):
    """``BRAIN_OPERATOR_IDENTITIES`` holds a value that is not a service name. Fixed text."""


def refusal(status: int) -> HTTPException:
    """The one fixed answer for ``status`` (401, 403 or 503), whatever the reason."""
    headers = {**NO_STORE, "WWW-Authenticate": "Bearer"} if status == 401 else dict(NO_STORE)
    return HTTPException(status, detail=_DETAILS[status], headers=headers)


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


async def _caller(authenticator: CallerAuthenticator | None, token: str) -> Caller | None:
    if authenticator is None:
        return None
    try:
        return await authenticate(
            authenticator, token, timeout_seconds=authentication_timeout_seconds
        )
    except Exception:
        return None


async def authenticate_operator(
    authenticator: CallerAuthenticator | None, authorization: list[str], operators: frozenset[str]
) -> str:
    """Phase one: the name of a listed service caller, or the fixed 401 or 403. No connection."""
    token = _token(authorization)
    caller = None if token is None else await _caller(authenticator, token)
    if caller is None:
        _log.info("operator refused", extra={"fields": {"status": 401}})
        raise refusal(401) from None
    if caller.kind != SERVICE or caller.identity not in operators:
        _log.info("operator refused", extra={"fields": {"status": 403}})
        raise refusal(403) from None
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
        _log.info("operator refused", extra={"fields": {"status": 403}})
        raise refusal(403) from None
    raise unavailable(error) from None
