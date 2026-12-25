"""What the worker carries out for an operator who asked for it: ``reindex``, ``check_index`` and
``rebuild_index`` (``docs/work/M13-21.md`` decisions 2 to 4). They are the functions of the two
commands of the same names.

:func:`run` is the worker's one task beside its engine. The core's loop takes the requests, looks
at them again and writes how they end. Nothing here uses the engine's pool: each transaction has a
connection of its own, and a check or a rebuild a pool of its own for as long as it works, which is
built when it begins. So a deployment that cannot build one still starts, and a sync never waits
for a rebuild's connection.

The worker does not know which names may operate the platform. It looks that the one in whose name
something is done is an enabled identity.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, Final

import psycopg

from brain.config import Settings
from brain.core import service_identities
from brain.core.catalog import sources
from brain.core.db import connection_kwargs
from brain.core.engine_reasons import reason_of
from brain.core.operator_request_loop import CarryOut, RequestLoop
from brain.core.operator_request_policy import WORKER
from brain.core.operator_request_steps_policy import DONE, FAILED, Report, Steps
from brain.core.operator_requests import Request
from brain.search.search_errors import IndexBusy, RebuildBusy
from brain.worker import rebuild_index, reindex

logger = logging.getLogger(__name__)

STOP_SECONDS: Final = 5.0
"""How long the loop has after a stop to end what it carries out and to write that."""

REMOVED: Final = "removed"
SOURCE_OFF: Final = "source_off"
BUSY: Final = "busy"
INCOMPLETE: Final = "incomplete"
_REFUSED: Final[Mapping[str, str]] = {
    reindex.UNKNOWN_SOURCE: REMOVED,
    reindex.DISABLED_SOURCE: SOURCE_OFF,
    reindex.REBUILDING: BUSY,
}

Outcome = tuple[str | None, Report | None]
"""The code of a step that failed, None for one that is done, and its report."""


@contextlib.asynccontextmanager
async def connected(settings: Settings) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    """A connection that is closed afterwards, and with it whatever lock its session has."""
    conn = await psycopg.AsyncConnection.connect(**connection_kwargs(settings), autocommit=True)
    try:
        async with conn:
            yield conn
    finally:
        await conn.close()  # also when a cancellation cut the end of the block above


async def _reindex(settings: Settings, request: Request, step: Mapping[str, Any]) -> Outcome:
    """Done when the job is queued: it can take hours, and the queue has it from there."""
    assert request.source_id is not None  # the loop has looked
    async with connected(settings) as conn:
        source = await sources.get(conn, request.source_id)
        if source is not None and source.removed_at is not None:
            return REMOVED, None
        try:
            return None, {"job_id": str(await reindex.queue(conn, source))}
        except reindex.Refused as refused:
            return _REFUSED[str(refused)], None


async def _check_index(settings: Settings, request: Request, step: Mapping[str, Any]) -> Outcome:
    """Done when it was looked at, whatever was found."""
    async with rebuild_index.opened(settings, rebuild_index.POOL_NEEDED) as parts:
        found = await rebuild_index.check(parts)
    return None, {
        "state": found.state,
        "index": found.index,
        "documents": found.documents,
        "indexed": found.indexed,
        "pending": found.pending,
    }


async def _rebuild_index(settings: Settings, request: Request, step: Mapping[str, Any]) -> Outcome:
    async with rebuild_index.opened(settings, rebuild_index.POOL_NEEDED) as parts:
        made = await rebuild_index.rebuild(
            parts, lock_wait=step["lock_wait_seconds"], grace=step["grace_seconds"]
        )
    return INCOMPLETE if made.catch_up_failed else None, {
        "index": made.index,
        "replaced": len(made.replaced),
        "sources": made.sources,
        "items": made.items,
        "documents": made.documents,
        "catch_up_failed": made.catch_up_failed,
    }


Action = Callable[[Settings, Request, Mapping[str, Any]], Awaitable[Outcome]]
ACTIONS: Final[Mapping[str, Action]] = {
    "reindex": _reindex,
    "check_index": _check_index,
    "rebuild_index": _rebuild_index,
}


def carrying_out(settings: Settings) -> CarryOut:
    """The steps in order; the first that fails ends the request."""

    async def carry_out(request: Request, ended: Steps) -> str | None:
        for step in request.steps:
            try:
                code, report = await ACTIONS[step["action"]](settings, request, step)
            except (IndexBusy, RebuildBusy):
                code, report = BUSY, None
            ended(DONE if code is None else FAILED, code, report)
            if code is not None:
                return code
        return None

    return carry_out


def _loop_ended(task: asyncio.Task[None]) -> None:
    """The loop ends by itself only at a stop; an error of it is a mistake in it."""
    if not task.cancelled() and (error := task.exception()) is not None:
        fields = {"error_type": reason_of(error)}
        logger.error("worker_requests_crashed", extra={"fields": fields})


async def run(
    settings: Settings, stop: asyncio.Event, *, carry_out: CarryOut | None = None
) -> None:
    """Carry out what is asked of the worker until ``stop`` is set, which cancels it. It has
    :data:`STOP_SECONDS` then. An error of the loop does not come out. Tests give ``carry_out``."""

    async def may_act(name: str) -> bool:
        async with connected(settings) as conn:
            return await service_identities.is_enabled(conn, name)

    loop = RequestLoop(
        WORKER,
        connect=lambda: connected(settings),
        carry_out=carry_out or carrying_out(settings),
        may_act=may_act,
        stop=stop,
    )
    task = asyncio.create_task(loop.run())
    task.add_done_callback(_loop_ended)
    try:
        await stop.wait()
        await asyncio.wait({task}, timeout=STOP_SECONDS)
    finally:
        task.cancel()
