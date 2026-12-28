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
unknown or disabled service identity. 503: the authenticator could not judge the credentials
(``AuthenticationUndecided``, the guard's time-out included), the mapping provider, the database, a
stored service identity or anything else failed, or the run went over its hold bound; the run never
continues with fewer principals. 429: the client's rate limit (``brain.api.rate_limiter``), checked
before anything else, so a request over it gets 429 whatever its headers. The precedence is 429,
401 or the authenticator's 503, then 400, then 403 and 503. No other request header
(``X-Brain-Identity``, ``X-Brain-Service`` or any other) affects the run identity.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Final
from uuid import UUID

import psycopg
from fastapi import FastAPI, HTTPException, Request

from brain.api import auth_outcome, refusals
from brain.api.client_key_calc import UNKNOWN_CLIENT, ClientKey, client_key
from brain.api.rate_limiter import Admission, RateLimiter
from brain.api.refusals import refusal as _refusal
from brain.api.request_metrics import RequestMetrics
from brain.api.run_headers import InvalidRunHeader, bearer_token, run_scope

# Phase two lives in ``brain.api.run_scope_in``; its names stay importable from here.
from brain.api.run_scope_in import SCOPE_INCOMPLETE as SCOPE_INCOMPLETE
from brain.api.run_scope_in import SCOPE_REFUSALS as SCOPE_REFUSALS
from brain.api.run_scope_in import CallerRun as CallerRun
from brain.api.run_scope_in import RunContext as RunContext
from brain.api.run_scope_in import scope_in as scope_in
from brain.api.run_scope_in import unavailable as _unavailable
from brain.api.snapshot import Connection, snapshot, timeout_ms
from brain.core.identity import (
    AUTHENTICATION_TIMEOUT_SECONDS,
    MAPPING_TIMEOUT_SECONDS,
    AuthenticationUndecided,
    Caller,
    CallerAuthenticator,
    DirectoryIdentity,
    MappingProvider,
    authenticate,
    map_principals,
)
from brain.core.principals import Subject
from brain.core.run_bound import run_bound

# The fixed details, under the names they had before ``brain.api.refusals`` held them.
INVALID_CREDENTIALS: Final = refusals.INVALID_CREDENTIALS
FORBIDDEN: Final = refusals.FORBIDDEN
UNAVAILABLE: Final = refusals.UNAVAILABLE
INVALID_SOURCES: Final = refusals.INVALID_SOURCES

# The hold bound of a run (``BRAIN_API_RUN_TIMEOUT_SECONDS``), in seconds.
DEFAULT_RUN_TIMEOUT_SECONDS: Final = 10.0

_log = logging.getLogger("brain.api.run_identity")

ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]


@dataclass(frozen=True)
class RunIdentityConfig:
    """The adapters a run identity needs. Without an authenticator nothing authenticates."""

    authenticator: CallerAuthenticator | None
    mapping_provider: MappingProvider | None
    connections: ConnectionFactory
    authentication_timeout: float = AUTHENTICATION_TIMEOUT_SECONDS
    mapping_timeout: float = MAPPING_TIMEOUT_SECONDS
    # Without a limiter nothing is limited here: ``create_app`` always installs one.
    limiter: RateLimiter | None = None
    metrics: RequestMetrics | None = None
    run_timeout: float = DEFAULT_RUN_TIMEOUT_SECONDS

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


async def _caller(config: RunIdentityConfig, authorization: list[str]) -> tuple[Caller | None, str]:
    """The authenticated caller, or None, and the outcome (``brain.api.auth_outcome``). The
    outcome is ``undecided`` or ``timeout`` when, and only when, nobody judged the credentials."""
    try:
        token = bearer_token(authorization)
    except Exception:
        return None, auth_outcome.NO_CREDENTIALS
    if config.authenticator is None:
        return None, auth_outcome.UNCONFIGURED
    observer = auth_outcome.Observer(config.authenticator)
    caller: Caller | None = None
    try:
        caller = await authenticate(observer, token, timeout_seconds=config.authentication_timeout)
    except AuthenticationUndecided:
        late = observer.outcome() == auth_outcome.TIMEOUT
        return None, auth_outcome.TIMEOUT if late else auth_outcome.UNDECIDED
    except Exception:
        caller = None
    return caller, auth_outcome.OK if caller is not None else observer.outcome()


def _known_kind(caller: Caller) -> bool:
    if caller.kind == "service":
        return True
    if caller.kind != "user":
        return False
    try:
        DirectoryIdentity(caller.identity)
    except Exception:
        return False
    return True


def _admit(config: RunIdentityConfig, client: ClientKey) -> Admission | None:
    """The client's admission, or the fixed 429 (raised here, outside any ``except`` block)."""
    limiter = config.limiter
    if limiter is None:
        return None
    admitted = limiter.admit(client.key, limiter.now())
    if isinstance(admitted, Admission):
        return admitted
    if config.metrics is not None:
        config.metrics.rate_limited(admitted.bucket)
    raise refusals.rate_limited(admitted.retry_after) from None


def _settle(
    config: RunIdentityConfig, admission: Admission | None, outcome: str | None, bucket: str
) -> None:
    if outcome is not None:
        # The outcome and the kind of key only: never the address, the token or the caller.
        fields = {"outcome": outcome, "client_bucket": bucket}
        _log.info("authentication", extra={"fields": fields})
        if config.metrics is not None:
            config.metrics.authentication(outcome)
    if admission is not None and config.limiter is not None:
        config.limiter.settle(admission, outcome, config.limiter.now())


async def authenticate_run(
    config: RunIdentityConfig,
    authorization: list[str],
    sources: list[str],
    *,
    client: ClientKey | None = None,
) -> CallerRun:
    """Phase one: the caller, the requested sources and a user's subject. Borrows no connection.

    The client's rate limit comes first (429), before any header is read; a caller that passes no
    ``client`` is limited under the ``unknown`` key. Exactly one authentication outcome is
    recorded once it is known; none if the request is cancelled first."""
    key = UNKNOWN_CLIENT if client is None else client
    admission = _admit(config, key)
    outcome: str | None = None
    caller: Caller | None = None
    requested: frozenset[UUID] | None = None
    valid = False
    try:
        caller, outcome = await _caller(config, authorization)
        if caller is not None:
            try:
                requested, valid = run_scope(sources), True
            except InvalidRunHeader:
                valid = False
            if valid and not _known_kind(caller):
                outcome = auth_outcome.REJECTED
    finally:
        _settle(config, admission, outcome, key.bucket)
    if outcome in (auth_outcome.UNDECIDED, auth_outcome.TIMEOUT):
        raise _refusal(503) from None
    if caller is None or (valid and outcome != auth_outcome.OK):
        raise _refusal(401) from None
    if not valid:
        raise _refusal(400) from None
    if caller.kind == "service":
        return CallerRun(caller, requested, None)
    return CallerRun(caller, requested, await _user_subject(config, caller))


def run_timed_out(config: RunIdentityConfig, error: BaseException) -> bool:
    """Whether ``error`` is a run going over its hold bound; counted if so."""
    timed_out = isinstance(error, (TimeoutError, psycopg.errors.QueryCanceled))
    if timed_out and config.metrics is not None:
        config.metrics.run_timeout()
    return timed_out


async def resolve(
    config: RunIdentityConfig,
    authorization: list[str],
    sources: list[str],
    *,
    client: ClientKey | None = None,
) -> RunContext:
    """The :class:`RunContext` for these header values, or an ``HTTPException`` (fixed text).

    Both phases: :func:`authenticate_run`, then one connection from ``config.connections``, one
    snapshot and :func:`scope_in` on it, all within ``config.run_timeout`` seconds (503 past it)."""
    run = await authenticate_run(config, authorization, sources, client=client)
    refused: int | None = None
    error = ""
    try:
        async with (
            run_bound(config.run_timeout),
            config.connections() as conn,
            snapshot(conn, statement_timeout_ms=timeout_ms(config.run_timeout)),
        ):
            try:
                context = await scope_in(conn, run)
            except HTTPException as exc:
                refused = exc.status_code  # 403 or 503, already logged by scope_in
                raise
        return context
    except Exception as exc:
        error = type(exc).__name__
        run_timed_out(config, exc)
    if refused is not None and refused in SCOPE_REFUSALS:
        raise _refusal(refused) from None
    raise _unavailable(error) from None


def client_of(request: Request, config: RunIdentityConfig) -> ClientKey:
    """The rate-limit key of ``request``'s client (``brain.api.client_key_calc``)."""
    peer = None if request.client is None else request.client.host
    trusted = () if config.limiter is None else config.limiter.trusted
    return client_key(peer, request.headers.getlist("x-forwarded-for"), trusted)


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
        config,
        headers.getlist("authorization"),
        headers.getlist("x-brain-sources"),
        client=client_of(request, config),
    )
