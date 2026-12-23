"""A rate limit of the whole source for the M12-20 tests (``docs/work/M12-20.md``).

SYNTHETIC FIXTURES, on the rig of ``retired_support``: real PostgreSQL, the fake connector and
store, the real ``sync`` and ``reconcile`` handlers. Visibility is asked of ``brain.permissions``.
The limit is met at chosen reads, or once a budget of reads is spent, and then by every later read,
as at a real source; ``late`` keeps the reads made after it was met.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from brain.core import ingest, reconcile
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, RateLimited
from brain.testing.fake_connector import revision_of
from tests.core.engine_support import make_job
from tests.core.retired_support import HoldRig

ALL = ["alice", "bob", "indexer"]  # the subjects of the rig: g, g and h, g and h
ONLY_H = ["bob", "indexer"]
RETRY_AFTER = 60


class SourceLimit:
    def __init__(self, hold: HoldRig) -> None:
        self.at: set[tuple[str, str]] = set()  # (method, external id) that meets the limit first
        self.budget: int | None = None  # reads left
        self.met: tuple[str, str] | None = None
        self.late: list[tuple[str, str]] = []
        self.answered: list[tuple[str, str]] = []

        def hook(method: str) -> Any:
            async def call(external_id: str) -> None:
                self._call(method, external_id)

            return call

        for method in ("fetch", "permissions"):
            hold.connector.hooks[method] = hook(method)

    def _call(self, method: str, external_id: str) -> None:
        if self.met is not None:
            self.late.append((method, external_id))
        elif (method, external_id) in self.at or self.budget == 0:
            self.met = (method, external_id)
        if self.met is not None:
            raise RateLimited(RETRY_AFTER)
        if self.budget is not None:
            self.budget -= 1
        self.answered.append((method, external_id))

    def reset(self, *at: tuple[str, str], budget: int | None = None) -> None:
        """The limit is off, but for ``at`` and ``budget``; the records start again."""
        self.at, self.budget, self.met = set(at), budget, None
        self.late.clear()
        self.answered.clear()


def change(hold: HoldRig, item: str, key: str, kind: str = "changed", **fields: Any) -> Change:
    """An event of ``item`` as the source has it now; ``fields`` replace its fields."""
    held = hold.rig.backend.items[item]
    revision = None if kind == "deleted" else revision_of(held.content)
    collection = None if kind == "deleted" else held.collection
    values = {"path": held.path, "source_revision": revision, "collection_id": collection}
    return Change(kind, item, key, **(values | fields))  # type: ignore[arg-type]


def refused(entry: Change) -> Change:
    """``entry`` with a title the guard refuses."""
    object.__setattr__(entry, "title", "title\x00")
    return entry


def batch(
    *entries: Change, to: str = "next", complete: bool = True, partial: bool = False
) -> ChangeBatch:
    return ChangeBatch(list(entries), Checkpoint(to), complete, partial=partial)


async def run_sync(hold: HoldRig, *batches: ChangeBatch) -> None:
    """One sync whose ``changes`` answers ``batches`` in turn."""
    left = list(batches)
    hold.connector.script = lambda: left.pop(0)
    job = make_job("sync", hold.rig.source_id)
    try:
        await ingest.sync(hold.rig.env, job)
    finally:
        hold.connector.script = None


async def last_run(hold: HoldRig) -> tuple[str, dict[str, Any]]:
    _, status, counts = (await hold.rig.runs())[-1]
    return status, counts


async def limited_sync(hold: HoldRig, *batches: ChangeBatch) -> dict[str, Any]:
    """The sync ends at the limit; returns its counts."""
    with pytest.raises(RateLimited) as caught:
        await run_sync(hold, *batches)
    assert caught.value.retry_after == RETRY_AFTER
    status, counts = await last_run(hold)
    assert (status, counts["error_class"]) == ("failed", "RateLimited")
    return counts


async def run_reconcile(
    hold: HoldRig, key: str, attempt: int = 1, after_run: tuple[str, ...] = ()
) -> None:
    job = make_job("reconcile", hold.rig.source_id, key)
    job = dataclasses.replace(job, attempts=attempt)
    await reconcile.reconcile(hold.rig.env, job, after_run=after_run)


async def limited_reconcile(hold: HoldRig, key: str, attempt: int = 1) -> dict[str, Any]:
    """The reconcile ends at the limit, and triggers nothing; returns its counts."""
    with pytest.raises(RateLimited) as caught:
        await run_reconcile(hold, key, attempt, after_run=("a-pipeline",))
    assert caught.value.retry_after == RETRY_AFTER
    status, counts = await last_run(hold)
    assert (status, counts["error_class"]) == ("failed", "RateLimited")
    assert await hold.rig.one("SELECT count(*) FROM jobs") == 0
    return counts


def batch_size(hold: HoldRig, size: int) -> None:
    settings = hold.rig.settings.model_copy(update={"sync_batch_size": size})
    hold.rig.env = dataclasses.replace(hold.rig.env, settings=settings)


async def log(hold: HoldRig, item: str) -> list[tuple[str, str]]:
    return await hold.rig.changes(item)


async def pass_note(hold: HoldRig) -> list[tuple[Any, ...]]:
    return await hold.rig.rows(
        "SELECT partial, finished_at FROM coverage_sources WHERE source_id = %s",
        hold.rig.source_id,
    )


async def is_current(hold: HoldRig, item: str) -> bool:
    """The stored item is live, and its current revision is the source's."""
    held = hold.rig.backend.items[item]
    return not await hold.deleted(item) and await hold.rig.current_revision(item) == (
        revision_of(held.content),
        "fetched",
    )
