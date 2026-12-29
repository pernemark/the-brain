"""The operator app: ``GET /metrics`` for operators and ``GET /healthz`` (M12-1 decisions 1 to 8),
and the console when the composition root passes the connector types: its page (M13-7,
``brain.operations.console_page``) and its routes (M13-5, ``brain.operations.console_routes``;
M13-6, ``brain.operations.console_write_routes``; M13-20, ``brain.operations.fact_routes``;
M12-85, ``brain.operations.identity_routes``), and
the requests that are carried out later (M13-29, ``brain.operations.request_routes``), which a task
of the lifespan does (``brain.operations.request_performer``). With a second authenticator as
well, the operator MCP server at ``POST /mcp`` (M13-15, ``brain.operations.mcp_server``), whose
tools are requests to this same app through a door of their own. Such a request is refused before
the framework looks for its route unless a tool is for it (``brain.operations.operator_door``).

It is its own FastAPI app on its own listener (``python -m brain.operations``, or
``python -m brain.worker.console`` with the console), never mounted on the caller-facing app, and
it imports nothing from ``brain.api`` (``docs/work/M09-1.md`` decision 4). It has no docs or OpenAPI
routes. Operator data is operator-wide: an operator sees every source's id, connector type and
counts, whatever the read entitlement of its service identity.

A scrape of ``/metrics``:

1. Phase one (``operator_access.authenticate_operator``), with no connection borrowed: the bearer
   credentials through the deployment's authenticator (401 if they fail or none is configured, 503
   if it could not judge them in time), then the caller must be a ``service`` whose name is exactly
   in ``BRAIN_OPERATOR_IDENTITIES`` (403 otherwise).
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

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from datetime import UTC, datetime

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from brain.config import Settings
from brain.core.db import Database
from brain.core.identity import CallerAuthenticator
from brain.core.log import request_id_var
from brain.operations import operator_access, operator_door
from brain.operations.console_page import HEADERS as PAGE_HEADERS
from brain.operations.console_page import add_page_routes
from brain.operations.console_routes import ConsoleReads, add_console_routes
from brain.operations.console_write_routes import ConsoleWriteRoutes, add_write_routes
from brain.operations.fact_routes import add_fact_routes
from brain.operations.identity_routes import IdentityRoutes
from brain.operations.operator_read import ConnectionFactory, OperatorReads
from brain.operations.operator_scrape import Clock, Collector, Scrape
from brain.operations.read_snapshot import Connection
from brain.operations.request_performer import RequestPerformer
from brain.operations.request_routes import RequestRoutes, add_request_routes
from brain.operations.request_steps import RequestSteps
from brain.operations.test_place import Place

REQUEST_ID_HEADER = "X-Request-ID"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9-]{1,64}")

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


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _request_id_from(header_value: str | None) -> str:
    """Keep a safe caller value (at most 64 of ``[A-Za-z0-9-]``), otherwise generate one."""
    if header_value is not None and _REQUEST_ID_RE.fullmatch(header_value):
        return header_value
    return str(uuid.uuid4())


def _is_served(app: FastAPI, request: Request) -> bool:
    """False for a request that a tool made and no tool is for (``docs/work/M13-15.md``
    decision 3). Nothing of it has been read by then."""
    if operator_access.door_of(request.scope) == operator_access.CONSOLE:
        return True
    return operator_door.served(app.routes, request.scope)


def create_operator_app(
    settings: Settings,
    *,
    authenticator: CallerAuthenticator | None = None,
    collectors: Sequence[Collector] = (),
    connections: ConnectionFactory | None = None,
    clock: Clock | None = None,
    connector_types: Collection[str] | None = None,
    mcp_authenticator: CallerAuthenticator | None = None,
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

    ``mcp_authenticator`` serves ``POST /mcp`` beside the console, and is for that door alone.
    Without it, or without the console, the path is unknown and the MCP SDK is not imported.
    """
    pool: _Pool | None = None
    if connections is None:
        pool = _Pool(settings)
        connections = pool.connection
    reads = OperatorReads(settings, authenticator, connections, mcp_authenticator)
    clock = clock or _utc_now
    headers = operator_access.NO_STORE if connector_types is None else PAGE_HEADERS
    scrape = Scrape(settings, reads, collectors, clock)
    mcp: AbstractAsyncContextManager[None] = nullcontext()
    performer: RequestPerformer | None = None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The server ends first, and its calls with it; an error of the pool leaves as it is.
        async with nullcontext() if pool is None else pool.lifespan(app):
            if performer is not None:
                performer.start()
            try:
                async with mcp:
                    yield
            finally:
                ends = [reads.tasks.ended()]
                if performer is not None:
                    ends.append(performer.ended())
                await asyncio.gather(*ends)

    app = FastAPI(
        title="The Brain operator",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # a redirect repeats the request's Host
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = _request_id_from(request.headers.get(REQUEST_ID_HEADER))
        token = request_id_var.set(request_id)
        try:
            try:
                if _is_served(app, request):
                    response = await call_next(request)
                else:
                    response = operator_access.refused(403)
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
        body = await scrape.metrics(
            request.headers.getlist("authorization"), operator_access.door_of(request.scope)
        )
        return Response(body, media_type=CONTENT_TYPE)

    if connector_types is not None:
        console = ConsoleReads(settings, reads, connector_types, clock)
        add_console_routes(app, console)
        place = Place()  # for the page's test and for those of requests
        console_writes = ConsoleWriteRoutes(settings, console, place)
        add_write_routes(app, console_writes)
        steps = RequestSteps(settings, reads, console.directory, place, console_writes.writes)
        performer = RequestPerformer(reads, steps)
        add_request_routes(app, RequestRoutes(console, performer.wake))
        IdentityRoutes(console, clock, performer.wake).add_to(app)
        add_fact_routes(app, reads)
        add_page_routes(app)
    if connector_types is not None and mcp_authenticator is not None:
        from brain.operations.mcp_server import OperatorMcp  # it loads the SDK

        server = OperatorMcp(app, reads)
        app.router.routes.append(server.route)
        mcp = server.running()

    return app
