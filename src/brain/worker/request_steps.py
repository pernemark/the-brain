"""What the worker carries out for an operator who asked for it: ``reindex``, ``check_index`` and
``rebuild_index`` (``docs/work/M13-21.md`` decisions 2 to 4). They are the functions of the two
commands of the same names.

:func:`run` is the worker's one task beside its engine. The core's loop takes the requests, looks
at them again and writes how they end. Nothing here uses the engine's pool: each transaction has a
connection of its own, and a check or a rebuild a pool of its own for as long as it works, which is
built when it begins. So a deployment that cannot build one still starts, and a sync never waits
for a rebuild's connection. The connection, the thread that reads secret files and the end of the
loop are those of every such process (``brain.core.operator_request_process``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.config import Settings
from brain.core import operator_request_process
from brain.core.catalog import sources
from brain.core.engine_reasons import reason_of
from brain.core.job_types import DEAD, SUCCEEDED
from brain.core.operator_request_loop import CarryOut
from brain.core.operator_request_policy import WORKER
from brain.core.operator_request_process import Own, connected
from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    UNAVAILABLE,
    UNKNOWN,
    Report,
    Steps,
)
from brain.core.operator_requests import Request
from brain.search import reindex_job
from brain.search.search_errors import (
    EmbeddingsUnavailable,
    IndexBusy,
    IndexUnavailable,
    RebuildBusy,
)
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


async def _reindexing(conn: psycopg.AsyncConnection[Any], source_id: UUID) -> bool:
    """Whether a ``reindex`` job of this source has not ended: one that failed is tried again."""
    cursor = await conn.execute(
        "SELECT EXISTS (SELECT FROM jobs WHERE kind = %s AND state <> ALL(%s) "
        "AND payload ->> 'source_id' = %s)",
        (reindex_job.JOB_KIND, [SUCCEEDED, DEAD], str(source_id)),
    )
    return await cursor.fetchone() == (True,)


async def _reindex(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    """Done when the job is queued: it can take hours, and the queue has it from there."""
    assert request.source_id is not None  # the loop has looked
    async with connected(own) as conn:
        source = await sources.get(conn, request.source_id)
        if source is not None and source.removed_at is not None:
            return REMOVED, None
        if source is not None and source.enabled and await _reindexing(conn, source.id):
            return BUSY, None
        try:
            return None, {"job_id": str(await reindex.queue(conn, source))}
        except reindex.Refused as refused:
            return _REFUSED[str(refused)], None


def _opened(own: Own) -> AbstractAsyncContextManager[rebuild_index.Parts]:
    return rebuild_index.opened(own.settings, rebuild_index.POOL_NEEDED, build=own.files.run)


async def _check_index(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    """Done when it was looked at, whatever was found."""
    async with _opened(own) as parts:
        found = await rebuild_index.check(parts)
    return None, {
        "state": found.state,
        "index": found.index,
        "documents": found.documents,
        "indexed": found.indexed,
        "pending": found.pending,
    }


async def _rebuild_index(own: Own, request: Request, step: Mapping[str, Any]) -> Outcome:
    async with _opened(own) as parts:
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


Action = Callable[[Own, Request, Mapping[str, Any]], Awaitable[Outcome]]
ACTIONS: Final[Mapping[str, Action]] = {
    "reindex": _reindex,
    "check_index": _check_index,
    "rebuild_index": _rebuild_index,
}


def carrying_out(own: Own) -> CarryOut:
    """The steps in order; the first that fails ends the request. A search index or an embedding
    service that does not answer is no mistake of the platform: ``unavailable``, and what became
    of the step is unknown (``docs/work/M13-33.md``, amendment of 2026-12-25)."""

    async def carry_out(request: Request, ended: Steps) -> str | None:
        for step in request.steps:
            try:
                code, report = await ACTIONS[step["action"]](own, request, step)
            except (IndexBusy, RebuildBusy):
                code, report = BUSY, None
            except (IndexUnavailable, EmbeddingsUnavailable):
                ended(UNKNOWN, UNAVAILABLE)
                return UNAVAILABLE
            ended(DONE if code is None else FAILED, code, report)
            if code is not None:
                return code
        return None

    return carry_out


def _crashed(error: BaseException) -> None:
    fields = {"error_type": reason_of(error)}
    logger.error("worker_requests_crashed", extra={"fields": fields})


async def run(
    settings: Settings, stop: asyncio.Event, *, carry_out: CarryOut | None = None
) -> None:
    """Carry out what is asked of the worker until ``stop`` is set, which cancels it. It has
    :data:`STOP_SECONDS` then. An error of the loop does not come out. Tests give ``carry_out``."""
    own = Own(settings)
    await operator_request_process.run(
        own,
        WORKER,
        stop,
        carry_out=carry_out or carrying_out(own),
        stop_seconds=STOP_SECONDS,
        crashed=_crashed,
    )
