"""The operator app: ``GET /metrics`` for operators and ``GET /healthz`` (M12-1 decisions 1 to 8).

It is its own FastAPI app on its own listener (``python -m brain.operations``), never mounted on
the caller-facing app, and it imports nothing from ``brain.api`` (``docs/work/M09-1.md`` decision
4). It has no docs or OpenAPI routes. Operator data is operator-wide: an operator sees every
source's id, connector type and counts, whatever the read entitlement of its service identity.

A scrape of ``/metrics``:

1. Phase one (``operator_access.authenticate_operator``), with no connection borrowed: the bearer
   credentials through the deployment's authenticator (401 if they fail or none is configured),
   then the caller must be a ``service`` whose name is exactly in ``BRAIN_OPERATOR_IDENTITIES``
   (403 otherwise).
2. One pooled connection and one ``REPEATABLE READ READ ONLY`` snapshot with ``SET LOCAL
   statement_timeout`` (``brain.operations.read_snapshot``), always rolled back; an
   ``asyncio.timeout`` of the same length bounds the whole read. Inside it, the stored service
   identity must be enabled (403 otherwise), then the catalog metrics are read
   (``brain.operations.catalog_metrics``) and every collector is called.
3. The body is rendered (``brain.operations.exposition_calc``). Any failure in 2 or 3 is the one
   fixed 503: never a partial body.

The rendered body is cached for ``BRAIN_OPERATOR_METRICS_CACHE_SECONDS`` (0 turns it off). The
cache holds operator-wide data with no per-caller dimension and is served only after that
request's own operator check has passed in a fresh snapshot, never to a refused request.

Answers carry ``Cache-Control: no-store``; refusals have one fixed body and header set per status
(``operator_access``). Without an injected ``connections`` factory the app's pool is built and
opened in its lifespan, never in :func:`create_operator_app`, so building the app reads no secret.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from brain.config import Settings
from brain.core.db import Database
from brain.core.identity import CallerAuthenticator
from brain.core.log import request_id_var
from brain.operations import catalog_metrics, operator_access
from brain.operations.exposition_calc import render
from brain.operations.read_snapshot import Connection, read_snapshot

REQUEST_ID_HEADER = "X-Request-ID"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

ConnectionFactory = Callable[[], AbstractAsyncContextManager[Connection]]
Collector = Callable[[], Iterable[object]]
Clock = Callable[[], datetime]

_log = logging.getLogger("brain.operations")


class PoolClosed(Exception):
    """The operator pool is not open. Fixed text."""


class _Pool:
    """The operator app's own pool, open only between startup and shutdown. Holds no caller."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._database: Database | None = None

    def __repr__(self) -> str:
        return "<OperatorPool>"

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncIterator[None]:
        database: Database | None = None
        try:
            database = Database(self._settings)  # reads the secret file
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


class _Cache:
    """The last rendered body and when it was rendered. Operator-wide; no caller dimension."""

    def __init__(self, seconds: int) -> None:
        self._ttl = timedelta(seconds=seconds)
        self._held: tuple[datetime, str] | None = None

    def __repr__(self) -> str:
        return "<MetricsCache>"

    def get(self, now: datetime) -> str | None:
        """The cached body if it was rendered at most the cache time before ``now``."""
        held = self._held
        if held is None or not held[0] <= now < held[0] + self._ttl:
            return None
        return held[1]

    def put(self, now: datetime, body: str) -> None:
        if self._ttl > timedelta(0):
            self._held = (now, body)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _request_id_from(header_value: str | None) -> str:
    """Keep a safe caller value (at most 64 of ``[A-Za-z0-9-]``), otherwise generate one."""
    if header_value is not None and _REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return str(uuid.uuid4())


class _Scrape:
    """Everything a scrape needs; built once per app. Holds no caller and no credential."""

    def __init__(
        self,
        settings: Settings,
        authenticator: CallerAuthenticator | None,
        collectors: Sequence[Collector],
        connections: ConnectionFactory,
        clock: Clock,
    ) -> None:
        self.operators = operator_access.operator_names(settings.operator_identities)
        self.authenticator = authenticator
        self.collectors = tuple(collectors)
        self.connections = connections
        self.clock = clock
        self.timeout = settings.operator_timeout_seconds
        self.window = settings.operator_run_window_seconds
        self.cache = _Cache(settings.operator_metrics_cache_seconds)

    def __repr__(self) -> str:
        return "<OperatorScrape>"

    async def _read(self, conn: Connection, now: datetime) -> str:
        """The body for ``now``, read on ``conn`` (inside the snapshot, after the check)."""
        cached = self.cache.get(now)
        if cached is not None:
            return cached
        started = time.perf_counter()
        catalog = list(await catalog_metrics.catalog_samples(conn, now, self.window))
        collected: list[object] = []
        for collector in self.collectors:
            collected.extend(collector())
        catalog.append((catalog_metrics.SCRAPE_DURATION, (), time.perf_counter() - started))
        body, dropped = render(catalog_metrics.FAMILIES, catalog, collected)
        if dropped:
            _log.warning("metric samples dropped", extra={"fields": {"dropped": dropped}})
        self.cache.put(now, body)
        return body

    async def metrics(self, authorization: list[str]) -> str:
        """The exposition body for an operator, or a fixed 401, 403 or 503."""
        name = await operator_access.authenticate_operator(
            self.authenticator, authorization, self.operators
        )
        refused: int | None = None
        error = ""
        try:
            async with asyncio.timeout(self.timeout):
                async with (
                    self.connections() as conn,
                    read_snapshot(conn, timeout_seconds=self.timeout),
                ):
                    try:
                        await operator_access.confirm_operator(conn, name)
                    except Exception as exc:
                        refused = getattr(exc, "status_code", None)  # 403 or 503, logged there
                        raise
                    return await self._read(conn, self.clock())
        except Exception as exc:
            error = type(exc).__name__
        if refused == 403:
            raise operator_access.refusal(403) from None
        if refused == 503:
            raise operator_access.refusal(503) from None
        raise operator_access.unavailable(error) from None


def create_operator_app(
    settings: Settings,
    *,
    authenticator: CallerAuthenticator | None = None,
    collectors: Sequence[Collector] = (),
    connections: ConnectionFactory | None = None,
    clock: Clock | None = None,
) -> FastAPI:
    """Build the operator app: ``GET /metrics`` (operators only) and ``GET /healthz``.

    Without an ``authenticator`` every scrape is 401. ``collectors`` are in-process sample sources
    a composition root passes in, each returning ``(name, labels, value)`` tuples; they are called
    only for an operator, inside the scrape. ``connections`` defaults to the app's own pool, opened
    in the lifespan; ``clock`` (UTC) to the system clock. An invalid name in
    ``BRAIN_OPERATOR_IDENTITIES`` raises ``InvalidOperatorIdentities`` here, with fixed text.
    """
    pool: _Pool | None = None
    if connections is None:
        pool = _Pool(settings)
        connections = pool.connection
    scrape = _Scrape(settings, authenticator, collectors, connections, clock or _utc_now)
    app = FastAPI(
        title="The Brain operator",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=None if pool is None else pool.lifespan,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _request_id_from(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                _log.error("unhandled error", extra={"fields": {"error": type(exc).__name__}})
                response = JSONResponse({"status": "error"}, status_code=500)
            response.headers[REQUEST_ID_HEADER] = request_id
            response.headers.update(operator_access.NO_STORE)
            route = getattr(request.scope.get("route"), "path", None)
            fields = {"route": route if type(route) is str else "<unmatched>"}
            _log.info("request", extra={"fields": {**fields, "status": response.status_code}})
            return response
        finally:
            request_id_var.reset(token)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics(request: Request) -> Response:
        body = await scrape.metrics(request.headers.getlist("authorization"))
        return Response(body, media_type=CONTENT_TYPE)

    return app
