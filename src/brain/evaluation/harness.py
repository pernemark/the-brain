"""Run a task set against a retriever: a warm-up pass, then a timed pass, one query at a time."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Callable, Sequence

from brain.core.exact_types import is_exactly
from brain.evaluation.retriever import HIT_LIMIT, RetrievedHit, Retriever
from brain.evaluation.run_record import (
    MAX_LINK_LENGTH,
    MAX_MILLIS,
    RecordedQuery,
    RecordedRun,
    error_name,
)
from brain.evaluation.tasks import Query, TaskSet

__all__ = ["run_tasks"]


class _InvalidAnswer(Exception):
    pass


def _links(answer: object) -> tuple[str, ...]:
    if not is_exactly(answer, list, tuple):
        raise _InvalidAnswer
    assert isinstance(answer, (list, tuple))
    if len(answer) > HIT_LIMIT:
        raise _InvalidAnswer
    links: list[str] = []
    for hit in answer:
        if not is_exactly(hit, RetrievedHit):
            raise _InvalidAnswer
        link = hit.link
        if not is_exactly(link, str) or len(link) > MAX_LINK_LENGTH:
            raise _InvalidAnswer
        links.append(link)
    return tuple(links)


async def _ask(retriever: Retriever, caller: str, query: Query, timeout: float) -> tuple[str, ...]:
    async with asyncio.timeout(timeout):
        answer: Sequence[RetrievedHit] = await retriever.search(caller, query, HIT_LIMIT)
    return _links(answer)


async def run_tasks(
    tasks: TaskSet,
    retriever: Retriever,
    *,
    clock: Callable[[], float] = time.perf_counter,
    timeout: float = 30.0,
) -> RecordedRun:
    """Warm up on every query (discarded), then time every query once, sequentially."""
    for task in tasks.tasks:
        for query in task.queries:
            with contextlib.suppress(Exception):  # the warm-up result is discarded
                await _ask(retriever, task.caller, query, timeout)
    recorded: list[RecordedQuery] = []
    for task in tasks.tasks:
        for index, query in enumerate(task.queries):
            error: str | None = None
            links: tuple[str, ...] = ()
            started = clock()
            try:
                links = await _ask(retriever, task.caller, query, timeout)
            except _InvalidAnswer:
                error = "InvalidAnswer"
            except Exception as exc:  # any failure of one query is recorded
                error = error_name(type(exc).__name__)
            elapsed = clock() - started
            millis = min(max(math.ceil(elapsed * 1000), 0), MAX_MILLIS)
            recorded.append(RecordedQuery(task.id, index, links, millis, error is not None, error))
    return RecordedRun(tasks.corpus, tasks.digest, tuple(recorded))
