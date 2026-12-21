"""Run identity: who a request runs as and over which sources (spec 5 "Read API", D4, D5).

:func:`run_context` is a FastAPI dependency. It authenticates the caller from
``Authorization: Bearer <token>`` only, through ``brain.core.identity.authenticate``, and builds a
:class:`RunContext`: the caller's :class:`Subject`, the :class:`EffectiveScope` the run covers and
its warnings.

- Unattended run (a ``service`` caller): the service identity is loaded by its exact name
  (``service_identities.load``); its entitlement is built by ``evaluator.service_entitlement``.
- User-initiated run (a ``user`` caller): principals come from the mapping provider through
  ``brain.core.identity.map_principals``; the entitlement is built by
  ``evaluator.user_entitlement``.

The requested run scope (``X-Brain-Sources``, see ``brain.api.run_headers``) is narrowed to the
entitlement by ``scope_policy.intersect`` alone; nothing here decides what anyone may see. A
dropped source leaves only the ``scope_incomplete`` warning, whatever the reason it was dropped.

Fail closed (D5): every refusal is an ``HTTPException`` with fixed text, raised outside any
``except`` block so it carries no ``__context__``, and nothing logs an exception's text. 401: no
or malformed credentials, or authentication failed. 403: an unknown or disabled service identity.
400: a malformed ``X-Brain-Sources``. 503: the mapping provider, the database, a stored service
identity or anything else failed; the run never continues with fewer principals. No other request
header (``X-Brain-Identity``, ``X-Brain-Service`` or any other) affects the run identity.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final

import psycopg
from fastapi import FastAPI, HTTPException, Request

from brain.api.run_headers import InvalidRunHeader, bearer_token, run_scope
from brain.config import Settings
from brain.core import service_identities
from brain.core.db import connection_kwargs
from brain.core.identity import (
    AUTHENTICATION_TIMEOUT_SECONDS,
    MAPPING_TIMEOUT_SECONDS,
    Caller,
    CallerAuthenticator,
    DirectoryIdentity,
    MappingProvider,
    authenticate,
    map_principals,
)
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.scope_policy import EffectiveScope, Entitlement, intersect

SCOPE_INCOMPLETE: Final = "scope_incomplete"
INVALID_CREDENTIALS: Final = "invalid_credentials"
FORBIDDEN: Final = "forbidden"
UNAVAILABLE: Final = "unavailable"
INVALID_SOURCES: Final = "invalid_sources"

_log = logging.getLogger("brain.api.run_identity")

Connection = psycopg.AsyncConnection[Any]
ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]


@dataclass(frozen=True)
class RunContext:
    """The subject a run acts as, the scope it covers and its warnings (D4)."""

    subject: Subject
    scope: EffectiveScope
    warnings: tuple[str, ...]

    def __repr__(self) -> str:
        return f"<RunContext {self.subject.kind} {self.scope!r} warnings={self.warnings}>"


@dataclass(frozen=True)
class RunIdentityConfig:
    """The adapters a run identity needs. Without an authenticator nothing authenticates."""

    authenticator: CallerAuthenticator | None
    mapping_provider: MappingProvider | None
    connections: ConnectionFactory
    authentication_timeout: float = AUTHENTICATION_TIMEOUT_SECONDS
    mapping_timeout: float = MAPPING_TIMEOUT_SECONDS

    def __repr__(self) -> str:
        return "<RunIdentityConfig>"


def database_connections(settings: Settings) -> ConnectionFactory:
    """A factory of short-lived connections from the service's database settings."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[Connection]:
        conn = await psycopg.AsyncConnection.connect(**connection_kwargs(settings))
        async with conn:
            yield conn

    return connect


def install(app: FastAPI, config: RunIdentityConfig) -> None:
    """Make :func:`run_context` available to the routes of ``app``."""
    app.state.run_identity = config


_HEADERS: Final = {
    401: {"WWW-Authenticate": "Bearer"},
}
_DETAILS: Final = {401: INVALID_CREDENTIALS, 403: FORBIDDEN, 400: INVALID_SOURCES, 503: UNAVAILABLE}


def _refusal(status: int) -> HTTPException:
    """The one fixed answer for ``status``: same body and headers whatever the reason."""
    headers = _HEADERS.get(status)
    return HTTPException(
        status, detail=_DETAILS[status], headers=None if headers is None else dict(headers)
    )


def _unavailable(error: str) -> HTTPException:
    # The class name only: an exception's text can carry an identity, a principal or a row.
    _log.warning("run identity unavailable", extra={"fields": {"error": error}})
    return _refusal(503)


async def _service_run(config: RunIdentityConfig, caller: Caller) -> tuple[Subject, Entitlement]:
    unknown = False
    error = ""
    try:
        async with config.connections() as conn:
            # The name exactly as authenticated: no folding, trimming or normalising.
            identity = await service_identities.load(conn, caller.identity)
            entitlement = await evaluator.service_entitlement(conn, identity)
        return identity.subject(), entitlement
    except service_identities.UnknownServiceIdentity:
        unknown = True
    except Exception as exc:
        error = type(exc).__name__
    if unknown:
        raise _refusal(403) from None
    raise _unavailable(error) from None


async def _user_run(config: RunIdentityConfig, caller: Caller) -> tuple[Subject, Entitlement]:
    try:
        directory = DirectoryIdentity(caller.identity)
    except Exception:
        directory = None
    if directory is None:
        raise _refusal(401) from None
    provider = config.mapping_provider
    if provider is None:
        raise _unavailable("NoMappingProvider") from None
    error = ""
    try:
        mapped = await map_principals(provider, directory, config.mapping_timeout)
        subject = Subject("user", caller.identity, mapped)
        async with config.connections() as conn:
            entitlement = await evaluator.user_entitlement(conn, subject)
        return subject, entitlement
    except Exception as exc:
        error = type(exc).__name__
    raise _unavailable(error) from None


async def _caller(config: RunIdentityConfig, authorization: list[str]) -> Caller:
    authenticator = config.authenticator
    caller: Caller | None = None
    try:
        token = bearer_token(authorization)
        if authenticator is not None:
            caller = await authenticate(
                authenticator, token, timeout_seconds=config.authentication_timeout
            )
    except Exception:
        caller = None
    if caller is None:
        raise _refusal(401) from None
    return caller


async def resolve(
    config: RunIdentityConfig, authorization: list[str], sources: list[str]
) -> RunContext:
    """The :class:`RunContext` for these header values, or an ``HTTPException`` (fixed text)."""
    caller = await _caller(config, authorization)
    try:
        requested, valid = run_scope(sources), True
    except InvalidRunHeader:
        requested, valid = None, False
    if not valid:
        raise _refusal(400) from None
    if caller.kind == "service":
        subject, entitlement = await _service_run(config, caller)
    elif caller.kind == "user":
        subject, entitlement = await _user_run(config, caller)
    else:
        raise _refusal(401) from None
    error = ""
    try:
        # A non-empty entitlement acts with exactly the subject's principals (M02-10 1).
        if entitlement.principals and entitlement.principals != subject.principals:
            raise ValueError("an entitlement holds other principals than its subject")
        scope = intersect(requested, entitlement)
        return RunContext(subject, scope, (SCOPE_INCOMPLETE,) if scope.narrowed else ())
    except Exception as exc:
        error = type(exc).__name__
    raise _unavailable(error) from None


async def run_context(request: Request) -> RunContext:
    """FastAPI dependency: the run identity of ``request``. Fails closed with fixed answers."""
    try:
        config = request.app.state.run_identity
    except AttributeError:
        config = None
    if type(config) is not RunIdentityConfig:
        raise _unavailable("NoRunIdentity") from None
    headers = request.headers
    return await resolve(
        config, headers.getlist("authorization"), headers.getlist("x-brain-sources")
    )
