"""The one interface the harness calls (D7) and a retriever that answers from a recorded run."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from brain.evaluation.run_record import HIT_LIMIT, RecordedRun
from brain.evaluation.tasks import Query

__all__ = ["HIT_LIMIT", "ReplayRetriever", "RetrievedHit", "Retriever"]


@dataclass(frozen=True)
class RetrievedHit:
    link: str


class Retriever(Protocol):
    async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]: ...


class ReplayRetriever:
    """Answers each ``(task id, query index)`` with the links recorded for it, in order."""

    def __init__(self, run: RecordedRun) -> None:
        self._links = {(q.task, q.index): q.links for q in run.queries}

    async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]:
        del caller
        links = self._links.get((query.task, query.index))
        if links is None:
            raise LookupError("no recorded query")
        return [RetrievedHit(link) for link in links[:limit]]
