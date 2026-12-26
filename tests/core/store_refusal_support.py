"""A content store that refuses writes, and a job that is tried again, for the tests of
``docs/work/M12-95.md``.

SYNTHETIC FIXTURES, on the rig of ``retired_support``: real PostgreSQL, the fake connector and
store, the real ``sync`` and ``reconcile`` handlers. Visibility is asked of ``brain.permissions``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from brain.core import ingest, reconcile
from brain.core.content_store import ContentStoreUnavailable
from brain.core.job_types import Job
from brain.testing.fake_content_store import FakeContentStore
from tests.core.engine_support import make_job
from tests.core.retired_support import HoldRig

HANDLERS = ("sync", "reconcile")
KINDS = ("extract", "notify")
UNAVAILABLE = "ContentStoreUnavailable"


class Refusing:
    """Refuses the write of an object: all, those of chosen contents, or by a script, whose next
    entry says whether the next write is refused. ``asked`` keeps every content it was given."""

    def __init__(self, store: FakeContentStore) -> None:
        self.everything = False
        self.contents: set[bytes] = set()
        self.script: list[bool] = []
        self.error: type[Exception] = ContentStoreUnavailable
        self.asked: list[bytes] = []
        real = store._write

        async def write(key: str, data: bytes) -> None:
            self.asked.append(data)
            chosen = self.everything or data in self.contents
            if self.script.pop(0) if self.script else chosen:
                raise self.error()
            await real(key, data)

        store._write = write  # type: ignore[method-assign]

    def accept(self) -> None:
        self.everything = False
        self.contents.clear()
        self.script.clear()


class Tries:
    """One ``sync`` or ``reconcile`` job of the rig's source and its attempts. It is made with the
    first of them, so what a test stored before is older."""

    def __init__(self, hold: HoldRig, kind: str, kinds: tuple[str, ...] = KINDS) -> None:
        self.hold = hold
        self.job: Job = dataclasses.replace(make_job(kind, hold.rig.source_id), attempts=0)
        self.made = False
        self.kinds = kinds
        self.run: Callable[..., Awaitable[None]] = (
            ingest.sync if kind == "sync" else reconcile.reconcile
        )

    async def attempt(self, number: int | None = None) -> None:
        """The next attempt, or the one with this number."""
        if not self.made:
            self.job = dataclasses.replace(self.job, created_at=self.hold.rig.clock())
            self.made = True
        self.job = dataclasses.replace(self.job, attempts=number or self.job.attempts + 1)
        await self.run(self.hold.rig.env, self.job, after_run=self.kinds)

    async def fails(
        self, error: type[Exception] = ContentStoreUnavailable, number: int | None = None
    ) -> dict[str, Any]:
        """The attempt ends with ``error``; its counts."""
        with pytest.raises(error):
            await self.attempt(number)
        status, counts = await self.last_run()
        assert (status, counts.pop("error_class")) == ("failed", error.__name__)
        return counts

    async def succeeds(self) -> dict[str, Any]:
        """The attempt succeeds; its counts."""
        await self.attempt()
        status, counts = await self.last_run()
        assert status == "succeeded"
        return counts

    async def last_run(self) -> tuple[str, dict[str, Any]]:
        """Status and counts of the last run of the job's kind; another one may be younger."""
        kinds = ("reconcile",) if self.job.kind == "reconcile" else ("backfill", "incremental")
        runs = [run for run in await self.hold.rig.runs() if run[0] in kinds]
        return runs[-1][1], runs[-1][2]


async def queued(hold: HoldRig) -> list[str]:
    """The kinds of the jobs that runs queued, for whatever run."""
    found = await hold.rig.rows(
        "SELECT kind FROM jobs WHERE starts_with(idempotency_key, 'pipeline:') ORDER BY kind"
    )
    return [row[0] for row in found]


def principals(hold: HoldRig, *groups: str) -> tuple[str, ...]:
    return tuple(g if g == "public" else hold.rig.principal(g) for g in groups)


def grant(hold: HoldRig, item: str, *groups: str) -> None:
    """The source gives ``item`` to exactly ``groups``, and says so with an event."""
    held = hold.rig.backend.items[item]
    held.principals = principals(hold, *groups)
    hold.rig.backend.change(item, held.content)


async def kept_but_place(hold: HoldRig, item: str) -> tuple[Any, ...]:
    """What an item keeps whose new content was not stored: log, revisions, path, and the state of
    its coverage; not the collection (``docs/work/M12-96.md``, amendment 2)."""
    states = await hold.rig.rows(
        "SELECT c.state, c.reason, c.updated_at FROM coverage_items c "
        "JOIN assets a ON a.id = c.asset_id WHERE a.source_id = %s AND a.external_id = %s",
        hold.rig.source_id,
        item,
    )
    tables = await hold.contents([item], ("asset_changes", "asset_revisions"))
    return tables, (await hold.rig.asset(item))[:4], states
