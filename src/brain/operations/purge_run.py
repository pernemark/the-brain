"""One run of the purge: which steps, in which order (``docs/work/M12-6.md`` decisions 2 to 9).

The replaced document indexes first, then every source in id order, then the extraction records
and the blobs, which cover the whole ledger. In a source: its items, batch by batch (documents,
entries, catalog rows and relationships), then the code index, then the mirrors. Each step finds
its work in what the stores hold now, so the next run finishes one that was stopped.

The command counts what is due before the run and records the run after it
(``docs/work/M12-24.md``): the last step, under the run's lock.

A step that fails or finds a lock held is noted by its code and the exception's class name, and the
run goes on: with the next source when the items could not be purged, since the later steps build on
them, otherwise with the next step. Everything is measured against one cutoff, taken from the
database's clock before the run.

Each package owns its queries; this module passes connections on. It decides nothing about who may
see content, and no step can make an item visible. Logs and reports hold ids, counts and codes.
"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final
from uuid import UUID

import psycopg

from brain.core import content_purge, git_mirror
from brain.core.catalog import purge as catalog
from brain.core.catalog import purge_runs
from brain.core.catalog.purge import Conn, PurgeSource
from brain.core.engine_env import Env
from brain.extraction import extraction_purge
from brain.relationships import store_purge
from brain.search import code_purge, index_purge
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy, RebuildBusy
from brain.search.zoekt_client import ZoektClient

logger = logging.getLogger("brain.operations.purge")

PURGE_BATCH: Final = 100
BUSY = (
    IndexBusy,
    RebuildBusy,
    psycopg.errors.LockNotAvailable,
    psycopg.errors.DeadlockDetected,
)
_REPOSITORY = re.compile(r"r([1-9][0-9]{0,18})")


@dataclass(frozen=True, slots=True)
class Moment:
    """The database's time at the start of the run, and the bound of the window by it."""

    now: datetime
    cutoff: datetime


@dataclass(frozen=True, slots=True)
class Problem:
    """A step that did not finish: its code, the class name of what stopped it, and its source."""

    step: str
    error: str
    busy: bool
    source_id: UUID | None

    def fields(self) -> dict[str, object]:
        source = None if self.source_id is None else str(self.source_id)
        state = "busy" if self.busy else "failed"
        return {"step": self.step, "state": state, "error_type": self.error, "source_id": source}


def _counts() -> dict[str, int]:
    names = (*catalog.CLASSES, "collections", "relationships", "repositories", "waiting", "mirrors")
    return dict.fromkeys(names, 0)


@dataclass
class Report:
    """What one run did. ``waiting``: repositories that Zoekt still serves, for the indexer."""

    totals: dict[str, int] = field(
        default_factory=lambda: {"indexes": 0, **_counts(), "records": 0, "blobs": 0}
    )
    problems: list[Problem] = field(default_factory=list)


@dataclass(frozen=True)
class Purge:
    env: Env
    search: OpenSearchClient
    zoekt: ZoektClient
    moment: Moment
    report: Report = field(default_factory=Report)

    @contextlib.asynccontextmanager
    async def _step(self, code: str, source_id: UUID | None = None) -> AsyncIterator[None]:
        """Run the body; a failure of it is noted and goes no further."""
        try:
            yield
        except Exception as error:
            problem = Problem(code, type(error).__name__, isinstance(error, BUSY), source_id)
            self.report.problems.append(problem)
            logger.warning("purge_step_stopped", extra={"fields": problem.fields()})

    async def count(self, conn: Conn) -> dict[str, int] | None:
        """The due items of each class by the run's cutoff; None, and a failed step, when they
        cannot be counted."""
        async with self._step("record"):
            return await catalog.count_due(conn, self.moment.cutoff)
        return None

    async def record(self, conn: Conn, due: dict[str, int]) -> None:
        """The last step of a run: count what is left and replace the record of the last run.
        ``due``: the count before the run."""
        async with self._step("record"):
            left = await catalog.count_due(conn, self.moment.cutoff)
            await purge_runs.record(
                conn,
                started_at=self.moment.now,
                failed_steps=len(self.report.problems),
                due_deleted=due["deleted"],
                due_retired=due["retired"],
                due_removed=due["removed"],
                left_deleted=left["deleted"],
                left_retired=left["retired"],
                left_removed=left["removed"],
            )

    async def run(self) -> Report:
        logger.info("purge_started", extra={"fields": {"cutoff": self.moment.cutoff.isoformat()}})
        totals = self.report.totals
        async with self._step("indexes"), self.env.connect() as conn:
            totals["indexes"] = await index_purge.purge_replaced(self.env, conn, self.search)
        sources: list[PurgeSource] = []
        async with self._step("sources"), self.env.connect() as conn:
            sources = await catalog.list_sources(conn, self.moment.cutoff)
        for source in sources:
            await self._source(source)
        before = content_purge.blob_cutoff(self.moment.now)
        async with self._step("records"), self.env.connect() as conn:
            totals["records"] = await extraction_purge.purge_records(conn, before)
        async with self._step("blobs"), self.env.connect() as conn:
            totals["blobs"] = await content_purge.purge_blobs(conn, self.env.store, before)
        stopped = len(self.report.problems)
        logger.info("purge_finished", extra={"fields": {**totals, "steps_stopped": stopped}})
        return self.report

    async def _source(self, source: PurgeSource) -> None:
        done = _counts()
        before = len(self.report.problems)
        async with self._step("items", source.id):
            await self._items(source, done)
        if len(self.report.problems) == before:
            async with self._step("code", source.id):
                code = await code_purge.purge_code(
                    self.env,
                    self.zoekt,
                    source.id,
                    source.connector_type,
                    enabled=source.enabled,
                    removed=source.removed,
                )
                done["repositories"], done["waiting"] = code.repositories, code.waiting
            async with self._step("mirrors", source.id):
                await self._mirrors(source, done)
        if any(done.values()):
            fields = {"source_id": str(source.id), **done}
            logger.info("purge_source", extra={"fields": fields})
        for name, count in done.items():
            self.report.totals[name] += count

    async def _items(self, source: PurgeSource, done: dict[str, int]) -> None:
        """The due items, while no index job of the source writes, then a removed source's
        collections."""
        cutoff = self.moment.cutoff
        async with self.env.connect() as conn:
            if await catalog.due_page(conn, source.id, cutoff, None, 1):
                async with index_purge.source_documents(
                    self.env, conn, self.search, source.id, source.connector_type
                ) as writer:
                    after: UUID | None = None
                    while page := await catalog.due_page(
                        conn, source.id, cutoff, after, PURGE_BATCH
                    ):
                        if writer is not None:
                            await index_purge.remove(writer, page)
                        await self._batch(conn, source, page, done)
                        after = page[-1]
            if source.removed:
                done["collections"] = await catalog.purge_collections(
                    conn, source.id, cutoff, self.moment.now
                )

    async def _batch(
        self, conn: Conn, source: PurgeSource, page: list[UUID], done: dict[str, int]
    ) -> None:
        """One transaction: the locks, what is still due under them, and its rows. An item that is
        not due any more keeps them all; the next index job writes its documents again."""
        async with conn.transaction():
            await catalog.hold(conn, source, page, self.moment.now)
            await store_purge.hold(conn, page)
            due = await catalog.still_due(conn, page, self.moment.cutoff)
            full = [item.id for item in due if not item.bare or source.removed]
            relationships = await store_purge.forget(conn, full)
            await catalog.purge_items(conn, due)
        done["relationships"] += relationships
        for item in due:
            done[item.kind] += 1

    async def _mirrors(self, source: PurgeSource, done: dict[str, int]) -> None:
        """Remove the mirrors of a removed source, and else those of purged repositories, each
        under the source's checkpoint lock, which a sync holds from its mirrors to its commit."""
        store = git_mirror.store_for_purge(self.env.settings, source.id)
        if not store.available:
            return
        keys = await store.keys()
        if not keys:
            return
        async with self.env.connect() as conn:
            for key in keys:
                async with self._step("mirrors", source.id):
                    async with conn.transaction():
                        gone = await self._gone(conn, source, key)
                    if not gone:  # most are live: no sync is waited for
                        continue
                    async with conn.transaction():
                        await catalog.hold_checkpoint(conn, source.id)
                        if await self._gone(conn, source, key):
                            await store.remove(key)
                            done["mirrors"] += 1

    async def _gone(self, conn: Conn, source: PurgeSource, key: str) -> bool:
        if source.removed:
            return True
        named = _REPOSITORY.fullmatch(key)
        if named is None:
            return False
        item = f"repo/{named[1]}"
        return await catalog.repository_gone(conn, source.id, item, self.moment.cutoff)
