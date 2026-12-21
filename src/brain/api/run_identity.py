"""Run identity: who a request runs as and over which sources (spec 5 "Read API", D4, D5).

A run identity is built in two phases.

1. :func:`authenticate_run` borrows no database connection. It authenticates the caller from
   ``Authorization: Bearer <token>`` only, through ``brain.core.identity.authenticate``, parses
   ``X-Brain-Sources`` (``brain.api.run_headers``) and, for a user, maps principals through
   ``brain.core.identity.map_principals``. Its :class:`CallerRun` holds no database state.
2. :func:`scope_in` reads through the connection it is given, inside the caller's snapshot
   (``brain.api.snapshot``), and never begins, commits or ends a transaction. For a ``service``
   caller the identity is loaded by its exact name (``service_identities.load``) and its
   entitlement built by ``evaluator.service_entitlement``; for a ``user`` the entitlement is built
   by ``evaluator.user_entitlement``. So identity, entitlement and every read of the run share one
   snapshot.

The requested run scope is narrowed to the entitlement by ``scope_policy.intersect`` alone; nothing
here decides what anyone may see. A dropped source leaves only the ``scope_incomplete`` warning,
whatever the reason it was dropped.

:func:`resolve` (and the dependency :func:`run_context`) runs both phases on one connection from the
configured factory, for uses that need the identity only. A route that reads the catalog uses
``brain.api.run_reads.read_in_run`` instead.

Fail closed (D5): every refusal is a fixed answer of ``brain.api.refusals``, raised outside any
``except`` block so it carries no ``__context__``, and nothing logs an exception's text. 401: no
or malformed credentials, or authentication failed. 400: a malformed ``X-Brain-Sources``. 403: an
unknown or disabled service identity. 503: the mapping provider, the database, a stored service
identity or anything else failed; the run never continues with fewer principals. The precedence is
401, then 400, then 403 and 503. No other request header (``X-Brain-Identity``,
``X-Brain-Service`` or any other) affects the run identity.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request

from brain.api import refusals
from brain.api.refusals import refusal as _refusal
from brain.api.run_headers import InvalidRunHeader, bearer_token, run_scope
from brain.api.snapshot import Connection, snapshot
from brain.core import service_identities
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
# The answers scope_in gives itself; any other failure in the snapshot is 503.
SCOPE_REFUSALS: Final = frozenset({403, 503})
# The fixed details, under the names they had before ``brain.api.refusals`` held them.
INVALID_CREDENTIALS: Final = refusals.INVALID_CREDENTIALS
FORBIDDEN: Final = refusals.FORBIDDEN
UNAVAILABLE: Final = refusals.UNAVAILABLE
INVALID_SOURCES: Final = refusals.INVALID_SOURCES

_log = logging.getLogger("brain.api.run_identity")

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


def install(app: FastAPI, config: RunIdentityConfig) -> None:
    """Make :func:`run_context` available to the routes of ``app``."""
    app.state.run_identity = config


def _unavailable(error: str) -> HTTPException:
    # The class name only: an exception's text can carry an identity, a principal or a row.
    _log.warning("run identity unavailable", extra={"fields": {"error": error}})
    return _refusal(503)


@dataclass(frozen=True)
class CallerRun:
    """The first phase of a run: who the caller is and what it asked for. No database state.

    ``subject`` is the mapped user subject, or ``None`` for a service (its subject comes from the
    stored identity, read inside the snapshot)."""

    caller: Caller
    requested: frozenset[UUID] | None
    subject: Subject | None

    def __repr__(self) -> str:
        return f"<CallerRun {self.caller.kind}>"


async def _service_run(conn: Connection, caller: Caller) -> tuple[Subject, Entitlement]:
    unknown = False
    error = ""
    try:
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


async def _user_subject(config: RunIdentityConfig, caller: Caller) -> Subject:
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
        return Subject("user", caller.identity, mapped)
    except Exception as exc:
        error = type(exc).__name__
    raise _unavailable(error) from None


async def _user_run(conn: Connection, subject: Subject) -> tuple[Subject, Entitlement]:
    error = ""
    try:
        return subject, await evaluator.user_entitlement(conn, subject)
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


async def authenticate_run(
    config: RunIdentityConfig, authorization: list[str], sources: list[str]
) -> CallerRun:
    """Phase one: the caller, the requested sources and a user's subject. Borrows no connection."""
    caller = await _caller(config, authorization)
    try:
        requested, valid = run_scope(sources), True
    except InvalidRunHeader:
        requested, valid = None, False
    if not valid:
        raise _refusal(400) from None
    if caller.kind == "service":
        return CallerRun(caller, requested, None)
    if caller.kind == "user":
        return CallerRun(caller, requested, await _user_subject(config, caller))
    raise _refusal(401) from None


async def scope_in(conn: Connection, run: CallerRun) -> RunContext:
    """Phase two: the :class:`RunContext` of ``run``, read through ``conn`` in the caller's
    snapshot. Begins, commits and ends no transaction."""
    if run.caller.kind == "service":
        subject, entitlement = await _service_run(conn, run.caller)
    elif run.caller.kind == "user" and run.subject is not None:
        subject, entitlement = await _user_run(conn, run.subject)
    else:
        raise _unavailable("NoSubject") from None
    error = ""
    try:
        # A non-empty entitlement acts with exactly the subject's principals (M02-10 1).
        if entitlement.principals and entitlement.principals != subject.principals:
            raise ValueError("an entitlement holds other principals than its subject")
        scope = intersect(run.requested, entitlement)
        return RunContext(subject, scope, (SCOPE_INCOMPLETE,) if scope.narrowed else ())
    except Exception as exc:
        error = type(exc).__name__
    raise _unavailable(error) from None


async def resolve(
    config: RunIdentityConfig, authorization: list[str], sources: list[str]
) -> RunContext:
    """The :class:`RunContext` for these header values, or an ``HTTPException`` (fixed text).

    Both phases: :func:`authenticate_run`, then one connection from ``config.connections``, one
    snapshot and :func:`scope_in` on it."""
    run = await authenticate_run(config, authorization, sources)
    refused: int | None = None
    error = ""
    try:
        async with config.connections() as conn, snapshot(conn):
            try:
                context = await scope_in(conn, run)
            except HTTPException as exc:
                refused = exc.status_code  # 403 or 503, already logged by scope_in
                raise
        return context
    except Exception as exc:
        error = type(exc).__name__
    if refused is not None and refused in SCOPE_REFUSALS:
        raise _refusal(refused) from None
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
