"""Run identity: who a request runs as and over which sources (spec 5 "Read API", D4, D5).

A run identity is built in two phases.

1. :func:`authenticate_run` borrows no database connection. It authenticates the caller from
   ``Authorization: Bearer <token>`` only, through ``brain.core.identity.authenticate``, parses
   ``X-Brain-Sources`` (``brain.api.run_headers``) and, for a user, maps principals through
   ``brain.core.identity.map_principals``. Its :class:`CallerRun` holds no database state.
2. :func:`scope_in` (``brain.api.run_scope_in``) reads through the connection it is given, inside
   the caller's snapshot (``brain.api.snapshot``), and never begins, commits or ends a transaction.
   For a ``service`` caller the identity is loaded by its exact name and its entitlement built by
   ``evaluator.service_entitlement``; for a ``user`` the entitlement is built by
   ``evaluator.user_entitlement``. So identity, entitlement and every read of the run share one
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

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Final

from fastapi import FastAPI, HTTPException, Request

from brain.api import refusals
from brain.api.refusals import refusal as _refusal
from brain.api.run_headers import InvalidRunHeader, bearer_token, run_scope

# Phase two lives in ``brain.api.run_scope_in``; its names stay importable from here.
from brain.api.run_scope_in import SCOPE_INCOMPLETE as SCOPE_INCOMPLETE
from brain.api.run_scope_in import SCOPE_REFUSALS as SCOPE_REFUSALS
from brain.api.run_scope_in import CallerRun as CallerRun
from brain.api.run_scope_in import RunContext as RunContext
from brain.api.run_scope_in import scope_in as scope_in
from brain.api.run_scope_in import unavailable as _unavailable
from brain.api.snapshot import Connection, snapshot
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

# The fixed details, under the names they had before ``brain.api.refusals`` held them.
INVALID_CREDENTIALS: Final = refusals.INVALID_CREDENTIALS
FORBIDDEN: Final = refusals.FORBIDDEN
UNAVAILABLE: Final = refusals.UNAVAILABLE
INVALID_SOURCES: Final = refusals.INVALID_SOURCES

ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]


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
