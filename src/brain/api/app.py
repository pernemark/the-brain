"""FastAPI application factory: liveness and readiness, the run identity and the read settings.

Without an injected ``connections`` factory, runs borrow from the service's connection pool
(``brain.core.db.Database``). The pool is built, opened and closed in the app's lifespan, never in
:func:`create_app`, so building the app reads no secret; before startup, after shutdown, or when
the pool could not be built, every run is 503.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from brain.api.refusals import invalid_request
from brain.api.run_identity import ConnectionFactory, RunIdentityConfig, install
from brain.api.run_reads import ReadSettings
from brain.api.snapshot import Connection
from brain.config import Settings
from brain.core.db import Database
from brain.core.health import Check, default_checks, run_checks
from brain.core.identity import CallerAuthenticator, MappingProvider
from brain.core.log import request_id_var
from brain.permissions import evaluator

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

_log = logging.getLogger("brain.api")


def _request_id_from(header_value: str | None) -> str:
    """Keep a safe caller value (at most 64 of ``[A-Za-z0-9-]``), otherwise generate one."""
    if header_value is not None and _REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return str(uuid.uuid4())


class PoolClosed(Exception):
    """The connection pool is not open. Fixed text."""


class _Pool:
    """The service's pool, open only between the app's startup and shutdown. Holds no caller."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._database: Database | None = None

    def __repr__(self) -> str:
        return "<Pool>"

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        database: Database | None = None
        try:
            # Reads the secret file; a missing one leaves the pool closed (runs are 503, and
            # /readyz reports the database), as the readiness check does.
            database = Database(self._settings)
        except Exception as exc:
            _log.error("database pool unavailable", extra={"fields": {"error": type(exc).__name__}})
        if database is None:
            yield
            return
        await database.open()
        self._database = database
        try:
            yield
        finally:
            self._database = None
            await database.close()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[Connection]:
        database = self._database
        if database is None:
            raise PoolClosed("the connection pool is not open")
        async with database.connection() as conn:
            yield conn


def create_app(
    settings: Settings,
    checks: Mapping[str, Check] | None = None,
    *,
    authenticator: CallerAuthenticator | None = None,
    mapping_provider: MappingProvider | None = None,
    connections: ConnectionFactory | None = None,
) -> FastAPI:
    """Build the app. ``checks`` default to ``default_checks(settings)``.

    ``authenticator`` and ``mapping_provider`` are the identity adapters of the run identity
    (``brain.api.run_identity``); the mechanism is a deployment decision, and without an
    authenticator every run is refused (401). ``connections`` defaults to the service's pool,
    opened in the lifespan. No route here returns content (M10).
    """
    readiness: Mapping[str, Check] = default_checks(settings) if checks is None else checks
    pool: _Pool | None = None
    factory: ConnectionFactory
    if connections is None:
        pool = _Pool(settings)
        factory = pool.connection
    else:
        factory = connections
    app = FastAPI(
        title="The Brain",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=None if pool is None else pool.lifespan,
    )
    install(app, RunIdentityConfig(authenticator, mapping_provider, factory))
    app.state.run_reads = ReadSettings(
        evaluator.freshness_from_settings(settings), evaluator.cache_from_settings(settings)
    )

    async def refuse_invalid_request(request: Request, exc: Exception) -> Response:
        # Never FastAPI's 422, whose body echoes the input: one fixed 400.
        return await http_exception_handler(request, invalid_request())

    app.add_exception_handler(RequestValidationError, refuse_invalid_request)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _request_id_from(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                # Never return or log exception text; the type is enough for an operator.
                _log.error(
                    "unhandled error",
                    extra={"fields": {"path": request.url.path, "error": type(exc).__name__}},
                )
                response = JSONResponse({"status": "error"}, status_code=500)
            response.headers[REQUEST_ID_HEADER] = request_id
            _log.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "status": response.status_code,
                        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    }
                },
            )
            return response
        finally:
            request_id_var.reset(token)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> JSONResponse:
        results = await run_checks(readiness)
        ready = all(results.values())
        body = {
            "status": "ok" if ready else "failed",
            "checks": {name: "ok" if passed else "failed" for name, passed in results.items()},
        }
        return JSONResponse(body, status_code=200 if ready else 503)

    return app
