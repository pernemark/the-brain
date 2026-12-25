"""The composition root: build the engine from settings and run it (M04-12 criterion 4).

:func:`run` takes these steps, in this order:

1. ``brain.core.log.configure(settings)``;
2. ``engine.check_pool(settings)``;
3. ``fetch_transport.tls_context(settings.fetch_ca_file)``: the TLS context of every later fetch is
   built and cached here, so a missing or invalid CA bundle stops the start, not the first sync
   (PR #154 note N1);
4. :func:`register_connectors` (``brain.worker.connectors.CONNECTORS``);
5. open the ``Database``;
6. build the content store and the ``Env``;
7. ``await job_handlers(env, resources)`` (``brain.worker.registry``) and check the registrations;
8. ``await engine.serve(env, stop_event, extra=handlers)``, and beside it one task that carries out
   the requests of an operator (``brain.worker.request_steps``);
9. on return or on any exception, close the one ``AsyncExitStack`` that owns the database and every
   resource the registrations put on it, in reverse order.

A failure in steps 2, 3, 4 or 7, or an ``InvalidRegistration`` from ``serve``, stops the start
before any job is leased, as :class:`StartupRefused` with a fixed code and message. The original
exception is neither its cause nor its context: it is raised outside the ``except`` block, and only
its type name is logged, at ``DEBUG`` (a CA bundle's path, content or ``ssl`` error text never
leaves).

That task is the only one beside ``serve`` (criterion 7, amended by M13-21). It uses none of the
engine's connections, and its end never ends the worker. It ends a few seconds after the stop event.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Coroutine, Iterable
from typing import Any, NoReturn

from brain.config import Settings
from brain.core import connector_api, db, engine, fetch_transport, job_types
from brain.core import log as core_log
from brain.core.content_ledger import ConnectionProvider
from brain.core.content_store import ContentStore
from brain.core.engine_env import Env
from brain.core.engine_errors import PoolTooSmall
from brain.core.job_registry import InvalidRegistration, JobHandler
from brain.core.s3_content_store import S3ContentStore
from brain.worker import registry, request_steps
from brain.worker.connectors import CONNECTORS

logger = logging.getLogger(__name__)

Entries = Iterable[tuple[str, connector_api.ConnectorFactory]]
JobHandlers = Callable[[Env, contextlib.AsyncExitStack], Awaitable[tuple[JobHandler, ...]]]
StoreFactory = Callable[[Settings, ConnectionProvider], ContentStore]
CarryRequests = Callable[[Settings, asyncio.Event], Coroutine[Any, Any, None]]

POOL_TOO_SMALL = "pool_too_small"
FETCH_CA_FILE = "fetch_ca_file"
CONNECTOR_REGISTRATION = "connector_registration"
JOB_REGISTRATION = "job_registration"
POOL_SETTINGS = ("BRAIN_DATABASE_POOL_MAX", "BRAIN_WORKER_CONCURRENCY")
_MESSAGES = {
    POOL_TOO_SMALL: "{setting} is too small for the worker's handlers",
    FETCH_CA_FILE: "BRAIN_FETCH_CA_FILE does not name a readable CA bundle",
    CONNECTOR_REGISTRATION: "a connector registration was refused",
    JOB_REGISTRATION: "a job handler registration was refused",
}


class StartupRefused(RuntimeError):
    """The worker refused to start; nothing was leased. ``code`` is one of the four codes."""

    def __init__(self, code: str, setting: str = POOL_SETTINGS[0]) -> None:
        self.code = code
        text = _MESSAGES[code].format(setting=setting)
        super().__init__(f"worker start-up refused ({code}): {text}")


def _pool_setting(error: Exception) -> str:
    """The setting a ``PoolTooSmall`` names (its fixed text starts with it)."""
    text = str(error) if isinstance(error, PoolTooSmall) else ""
    return next((name for name in POOL_SETTINGS if text.startswith(name)), POOL_SETTINGS[0])


def _refuse(code: str, error_type: str, setting: str = POOL_SETTINGS[0]) -> NoReturn:
    logger.debug(
        "worker_startup_refused_cause", extra={"fields": {"code": code, "error_type": error_type}}
    )
    raise StartupRefused(code, setting)


def register_connectors(entries: Entries) -> None:
    """``connector_api.register`` for each entry, in order; the core's error is raised unchanged."""
    for connector_type, factory in entries:
        connector_api.register(connector_type, factory)


Step = tuple[str, Callable[[], object]]


def _run_steps(steps: Iterable[Step]) -> None:
    """Each step in order. A failure is refused outside its ``except`` block (no chained
    original)."""
    for code, step in steps:
        try:
            step()
        except Exception as error:
            failed = (type(error).__name__, _pool_setting(error))
        else:
            continue
        _refuse(code, *failed)


def connector_checks(settings: Settings, connectors: Entries) -> None:
    """Steps 3 and 4: what every process that calls connectors needs (``brain.worker.console``
    too). :class:`StartupRefused` when one fails."""
    _run_steps(
        (
            (FETCH_CA_FILE, lambda: fetch_transport.tls_context(settings.fetch_ca_file)),
            (CONNECTOR_REGISTRATION, lambda: register_connectors(connectors)),
        )
    )


def _checks(settings: Settings, connectors: Entries) -> None:
    """Steps 2 to 4."""
    _run_steps(((POOL_TOO_SMALL, lambda: engine.check_pool(settings)),))
    connector_checks(settings, connectors)


async def _registrations(
    env: Env, resources: contextlib.AsyncExitStack, job_handlers: JobHandlers
) -> tuple[JobHandler, ...]:
    """Step 7: the pipeline registrations, refused unless the core's registry accepts them."""
    error_type: str | None = None
    try:
        handlers = tuple(await job_handlers(env, resources))
        engine.build_registry(env, handlers)
    except Exception as error:
        error_type = type(error).__name__
    if error_type is not None:
        _refuse(JOB_REGISTRATION, error_type)
    return handlers


async def run(
    settings: Settings,
    stop_event: asyncio.Event,
    *,
    connectors: Entries = CONNECTORS,
    job_handlers: JobHandlers = registry.job_handlers,
    store_factory: StoreFactory = S3ContentStore,
    carry_requests: CarryRequests = request_steps.run,
) -> None:
    """Start the engine from ``settings`` and run it until ``stop_event`` is set (see above)."""
    core_log.configure(settings)
    _checks(settings, connectors)
    async with contextlib.AsyncExitStack() as resources:
        database = db.Database(settings)
        await database.open()
        resources.push_async_callback(database.close)
        env = Env(
            settings,
            database.connection,
            store_factory(settings, database.connection),
            job_types.utc_now,
        )
        handlers = await _registrations(env, resources, job_handlers)
        logger.info(
            "worker_started",
            extra={
                "fields": {
                    "connector_types": sorted(connector_api.registered_types()),
                    "job_kinds": sorted(h.kind for h in handlers),
                }
            },
        )
        refused = False
        requests = asyncio.create_task(carry_requests(settings, stop_event))
        try:
            await engine.serve(env, stop_event, extra=handlers)
        except InvalidRegistration:
            refused = True
        finally:
            stop_event.set()  # also when the engine ended by an error
            await asyncio.wait({requests})
        if refused:
            _refuse(JOB_REGISTRATION, InvalidRegistration.__name__)
