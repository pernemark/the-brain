"""The operator app: ``GET /metrics`` for operators and ``GET /healthz`` (M12-1 decisions 1 to 8),
and the console when the composition root passes the connector types: its page (M13-7,
``brain.operations.console_page``) and its routes (M13-5, ``brain.operations.console_routes``;
M13-6, ``brain.operations.console_write_routes``).

It is its own FastAPI app on its own listener (``python -m brain.operations``, or
``python -m brain.worker.console`` with the console), never mounted on the caller-facing app, and
it imports nothing from ``brain.api`` (``docs/work/M09-1.md`` decision 4). It has no docs or OpenAPI
routes. Operator data is operator-wide: an operator sees every source's id, connector type and
counts, whatever the read entitlement of its service identity.

A scrape of ``/metrics``:

1. Phase one (``operator_access.authenticate_operator``), with no connection borrowed: the bearer
   credentials through the deployment's authenticator (401 if they fail or none is configured),
   then the caller must be a ``service`` whose name is exactly in ``BRAIN_OPERATOR_IDENTITIES``
   (403 otherwise).
2. One pooled connection and one ``REPEATABLE READ READ ONLY`` snapshot with ``SET LOCAL
   statement_timeout`` (``brain.operations.operator_read``), always rolled back; an
   ``asyncio.timeout`` of the same length bounds the whole read. Inside it, the stored service
   identity must be enabled (403 otherwise), then the catalog metrics are read
   (``brain.operations.catalog_metrics``, ``brain.operations.ingestion_metrics``,
   ``brain.operations.cost_metrics`` and ``brain.operations.purge_metrics``) and every collector is
   called.
3. The body is rendered (``brain.operations.exposition_calc``). Any failure in 2 or 3 is the one
   fixed 503: never a partial body.

The rendered body is cached for ``BRAIN_OPERATOR_METRICS_CACHE_SECONDS`` (0 turns it off). The
cache holds operator-wide data with no per-caller dimension and is served only after that
request's own operator check has passed in a fresh snapshot, never to a refused request.

Answers carry ``Cache-Control: no-store``, and with the console on all six headers of the page
(``console_page.HEADERS``), set in one place for every answer. Refusals have one fixed body and
header set per status (``operator_access``). Without an injected ``connections`` factory the app's
pool is built and opened in its lifespan, never in :func:`create_operator_app`, so building the app
reads no secret.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from brain.config import Settings
from brain.core.db import Database
from brain.core.identity import CallerAuthenticator
from brain.core.log import request_id_var
from brain.operations import (
    catalog_metrics,
    cost_metrics,
    ingestion_metrics,
    operator_access,
    purge_metrics,
)
from brain.operations.console_page import HEADERS as PAGE_HEADERS
from brain.operations.console_page import add_page_routes
from brain.operations.console_routes import ConsoleReads, add_console_routes
from brain.operations.console_write_routes import ConsoleWriteRoutes, add_write_routes
from brain.operations.exposition_calc import render
from brain.operations.operator_read import ConnectionFactory, OperatorReads
from brain.operations.read_snapshot import Connection

REQUEST_ID_HEADER = "X-Request-ID"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

Collector = Callable[[], Iterable[object]]
Clock = Callable[[], datetime]

_log = logging.getLogger("brain.operations")


class PoolClosed(Exception):
    """The operator pool is not open. Fixed text."""


class PoolNotClosed(Exception):
    """The operator pool did not close at the end. Fixed text."""


async def _close(database: Database) -> bool:
    """Close the pool. A failure is logged by its class name only: its text may hold connection
    data, and the server would log the error that leaves the lifespan."""
    try:
        await database.close()
    except Exception as exc:
        _log.error("database pool not closed", extra={"fields": {"error": type(exc).__name__}})
        return False
    return True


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
            closed = await _close(database)
        if not closed:  # outside every handler, so the cause is not chained
            raise PoolNotClosed("the connection pool did not close")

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
        reads: OperatorReads,
        collectors: Sequence[Collector],
        clock: Clock,
    ) -> None:
        self.reads = reads
        self.collectors = tuple(collectors)
        self.clock = clock
        self.window = settings.operator_run_window_seconds
        self.cache = _Cache(settings.operator_metrics_cache_seconds)
        self.purge_policy_set = settings.purge_retention_seconds is not None

    def __repr__(self) -> str:
        return "<OperatorScrape>"

    async def _read(self, conn: Connection, now: datetime) -> str:
        """The body for ``now``, read on ``conn`` (inside the snapshot, after the check)."""
        cached = self.cache.get(now)
        if cached is not None:
            return cached
        started = time.perf_counter()
        catalog = list(await catalog_metrics.catalog_samples(conn, now, self.window))
        catalog.extend(await ingestion_metrics.ingestion_samples(conn, now, self.window))
        catalog.extend(await cost_metrics.cost_samples(conn, now, self.window))
        catalog.extend(await purge_metrics.purge_samples(conn, self.purge_policy_set))
        collected: list[object] = []
        for collector in self.collectors:
            collected.extend(collector())
        catalog.append((catalog_metrics.SCRAPE_DURATION, (), time.perf_counter() - started))
        families = (
            *catalog_metrics.FAMILIES,
            *ingestion_metrics.FAMILIES,
            *cost_metrics.FAMILIES,
            *purge_metrics.FAMILIES,
        )
        body, dropped = render(families, catalog, collected)
        if dropped:
            _log.warning("metric samples dropped", extra={"fields": {"dropped": dropped}})
        self.cache.put(now, body)
        return body

    async def metrics(self, authorization: list[str]) -> str:
        """The exposition body for an operator, or a fixed 401, 403 or 503."""
        return await self.reads.read(authorization, lambda conn: self._read(conn, self.clock()))


def create_operator_app(
    settings: Settings,
    *,
    authenticator: CallerAuthenticator | None = None,
    collectors: Sequence[Collector] = (),
    connections: ConnectionFactory | None = None,
    clock: Clock | None = None,
    connector_types: Collection[str] | None = None,
) -> FastAPI:
    """Build the operator app: ``GET /metrics`` (operators only) and ``GET /healthz``.

    Without an ``authenticator`` every scrape is 401. ``collectors`` are in-process sample sources
    a composition root passes in, each returning ``(name, labels, value)`` tuples; they are called
    only for an operator, inside the scrape. ``connections`` defaults to the app's own pool, opened
    in the lifespan; ``clock`` (UTC) to the system clock. An invalid name in
    ``BRAIN_OPERATOR_IDENTITIES`` raises ``InvalidOperatorIdentities`` here, with fixed text.

    ``connector_types`` turns the console on (M13-5): None leaves exactly the two routes above; the
    registered types, also an empty collection, add the reads and the writes of ``/api/sources``
    (``docs/work/M13-9.md`` decision 24) and the page. A value that is no type name raises
    ``InvalidConnectorTypes``, and a file of the page that cannot be read ``PageFileUnavailable``.
    """
    pool: _Pool | None = None
    if connections is None:
        pool = _Pool(settings)
        connections = pool.connection
    reads = OperatorReads(settings, authenticator, connections)
    clock = clock or _utc_now
    headers = operator_access.NO_STORE if connector_types is None else PAGE_HEADERS
    scrape = _Scrape(settings, reads, collectors, clock)
    app = FastAPI(
        title="The Brain operator",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # a redirect repeats the request's Host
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
            response.headers.update(headers)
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

    if connector_types is not None:
        console = ConsoleReads(settings, reads, connector_types, clock)
        add_console_routes(app, console)
        add_write_routes(app, ConsoleWriteRoutes(settings, console))
        add_page_routes(app)

    return app
