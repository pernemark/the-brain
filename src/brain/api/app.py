"""FastAPI application factory: liveness and readiness, the run identity, the read settings and the
read routes (``brain.api.related_route``, ``brain.api.search_route``, ``brain.api.read_route``).

Without an injected ``connections`` factory, runs borrow from the service's connection pool
(``brain.core.db.Database``). The pool is built, opened and closed in the app's lifespan, never in
:func:`create_app`, so building the app reads no secret; before startup, after shutdown, or when
the pool could not be built, every run is 503.

The clients of ``search`` (``brain.api.search_engines``) and of ``read`` (``brain.api.read_store``)
are opened and closed in the same lifespan, unless the caller of :func:`create_app` gives them.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from brain.api import read_route, related_route, search_route
from brain.api.hold_bound import HoldBound
from brain.api.rate_limiter import RateLimiter
from brain.api.read_store import READS_MAX, StoreSlot
from brain.api.refusals import invalid_request
from brain.api.request_metrics import UNMATCHED, RequestMetrics
from brain.api.run_identity import ConnectionFactory, RunIdentityConfig, install
from brain.api.run_reads import ReadSettings
from brain.api.search_engines import EngineSlot, SearchEngines
from brain.api.snapshot import Connection
from brain.config import Settings
from brain.core.db import Database
from brain.core.health import Check, default_checks, run_checks
from brain.core.identity import CallerAuthenticator, MappingProvider
from brain.core.log import request_id_var
from brain.extraction.records import Blobs
from brain.permissions import evaluator
from brain.search.search_readiness import search_checks

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

_log = logging.getLogger("brain.api")


def _request_id_from(header_value: str | None) -> str:
    """Keep a safe caller value (at most 64 of ``[A-Za-z0-9-]``), otherwise generate one."""
    if header_value is not None and _REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return str(uuid.uuid4())


def _route(request: Request) -> str:
    """The matched route's path template (set by the router), never the raw path."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    return path if type(path) is str else UNMATCHED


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
    metrics: RequestMetrics | None = None,
    engines: SearchEngines | None = None,
    store: Blobs | None = None,
) -> FastAPI:
    """Build the app. ``checks`` default to ``default_checks(settings)`` and, when the deployment
    set ``search_url``, the check ``search`` (``brain.search.search_readiness``).

    ``authenticator`` and ``mapping_provider`` are the identity adapters of the run identity
    (``brain.api.run_identity``); the mechanism is a deployment decision, and without an
    authenticator every run is refused (401). ``connections`` defaults to the service's pool,
    opened in the lifespan. The routes that return data run as a caller.

    Every run is rate limited before authentication by a limiter built from ``settings``; there is
    no switch that turns it off. ``engines`` are the clients of ``search`` and ``store`` the content
    store of ``read``, for tests; by default the lifespan opens them from the settings. ``metrics``
    is the request recorder (a new one by default): a composition root passes its own to read
    ``samples()``. No route here serves them.
    """
    readiness: Mapping[str, Check] = (
        {**default_checks(settings), **search_checks(settings)} if checks is None else checks
    )
    pool: _Pool | None = None
    factory: ConnectionFactory
    if connections is None:
        pool = _Pool(settings)
        factory = pool.connection
    else:
        factory = connections
    slot = EngineSlot(settings, engines)
    content = StoreSlot(settings, store)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:  # closed in reverse order
            if pool is not None:
                await stack.enter_async_context(pool.lifespan(app))
            await stack.enter_async_context(slot.lifespan())
            await stack.enter_async_context(content.lifespan())
            yield

    app = FastAPI(
        title="The Brain",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    recorder = RequestMetrics() if metrics is None else metrics
    config = RunIdentityConfig(
        authenticator,
        mapping_provider,
        factory,
        limiter=RateLimiter.from_settings(settings),
        metrics=recorder,
        run_timeout=settings.api_run_timeout_seconds,
    )
    install(app, config)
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
            seconds = time.perf_counter() - started
            route = _route(request)
            recorder.request(route, request.method, response.status_code, seconds)
            _log.info(
                "request",
                extra={
                    "fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "route": route,
                        "status": response.status_code,
                        "duration_ms": round(seconds * 1000, 2),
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

    related_route.mount(app)
    # One of each per app. The MCP surface runs in a process of its own, with an app and bounds of
    # its own (M10-7).
    wait = settings.api_run_timeout_seconds / 4
    search_route.mount(app, slot.current, HoldBound(settings.searches_max, wait).slot)
    read_route.mount(app, content.current, HoldBound(READS_MAX, wait).slot)
    return app
