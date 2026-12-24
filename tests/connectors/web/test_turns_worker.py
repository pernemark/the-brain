"""A page whose links take longer than the lease lasts (criterion 5 of ``docs/work/M12-77.md``),
through the real worker on real PostgreSQL.

What a link costs is fixed and not measured: its normalisation holds the event loop for
:data:`LINK_SECONDS` of real time. So how long the page takes at least does not depend on the
machine, and a lease with room for a slow one is still far shorter. Synthetic pages only.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs
from brain.core.job_registry import JobHandler
from brain.core.job_types import Job

from . import known_support
from .crawl_support import html
from .known_support import Engine
from .sync_support import database
from .turns_support import AWAY, NORMALISE, Loop, costly

pytestmark = pytest.mark.anyio

LINK_SECONDS = 0.05  # so a turn is due after every link
LINKS = 200
LEASE = 5.0  # the links take at least twice as long
BEAT = 1.0  # beside the links a beat takes some eight turns of the loop, about half a second
BOUND = 120.0


def real_clock() -> datetime:
    return datetime.now(UTC)


async def enqueue(e: Engine, kind: str, payload: dict[str, str]) -> UUID:
    async with await psycopg.AsyncConnection.connect(e.url, autocommit=True) as conn:
        return await jobs.enqueue(conn, kind, payload, f"{kind}-{e.source_id}", clock=real_clock)


async def job_of(e: Engine, job_id: UUID) -> Job:
    async with await psycopg.AsyncConnection.connect(e.url, autocommit=True) as conn:
        found = await jobs.get(conn, job_id)
    assert found is not None
    return found


async def test_links_that_outlast_the_lease_end_in_the_first_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a turn the sync and the job beside it both lose their lease."""
    links = [f"{AWAY}/{n}" for n in range(LINKS)]
    pages = {"/": html(*links, "/last", title="Home"), "/last": html(title="Last")}
    began, over = asyncio.Event(), asyncio.Event()

    async def beside(job: Job) -> None:
        began.set()
        await over.wait()

    # A database of its own: the worker takes every job there is.
    with database() as url:
        async with known_support.engine(url, monkeypatch, pages) as e:
            other = await enqueue(e, "beside", {})
            stop = asyncio.Event()
            worker = asyncio.create_task(
                engine.run_worker(
                    e.env,
                    stop,
                    extra=(JobHandler("beside", beside),),
                    clock=real_clock,
                    poll_seconds=0.05,
                    lease_seconds=LEASE,
                    heartbeat_seconds=BEAT,
                )
            )
            try:
                async with asyncio.timeout(BOUND):
                    await began.wait()  # both hold a lease while the links are read
                    calls = costly(monkeypatch, NORMALISE, lambda: time.sleep(LINK_SECONDS))
                    sync = await enqueue(e, "sync", {"source_id": str(e.source_id)})

                    async def of(job_id: UUID) -> Job:
                        assert not worker.done(), "the worker stopped"
                        return await job_of(e, job_id)

                    while (job := await of(sync)).state != "succeeded" and job.attempts <= 1:
                        await asyncio.sleep(0.05)
                    over.set()
                    while (await of(other)).state == "running":
                        await asyncio.sleep(0.05)
            finally:
                over.set()
                stop.set()
                await worker
            ended = [await job_of(e, one) for one in (sync, other)]
            assert [(j.state, j.attempts) for j in ended] == [("succeeded", 1)] * 2
            assert len(calls) * LINK_SECONDS >= 2 * LEASE
            assert await e.live() == {"/", "/last"}


async def test_a_sync_cancelled_in_a_turn_writes_nothing(
    start: known_support.Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next one begins a new pass and writes everything (criterion 7)."""
    pages = {"/": html(*(f"/{n}" for n in range(30)), title="Home")}
    pages |= {f"/{n}": html(title=f"Page {n}") for n in range(30)}
    async with start(pages) as e:
        with monkeypatch.context() as patch:
            calls = costly(patch, NORMALISE, lambda: None)
            loop = Loop(patch, each_reading=1)
            task = asyncio.create_task(e.sync())

            def cancel() -> None:
                if len(calls) == 20:
                    task.cancel()

            loop.in_turn = cancel
            with pytest.raises(asyncio.CancelledError):
                await task
            assert len(calls) == 20
        assert await e.live() == set()
        assert await e.change_log() == []
        await e.sync()
        assert await e.live() == await e.shown() == set(pages)
