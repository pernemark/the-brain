"""A cut path during a sync, as the client sees it (M12-57 criterion 2, ``docs/work/M12-57.md``).
Real PostgreSQL, the engine's worker, the fake connector; synthetic data only.

The connection of a sync that holds the checkpoint row of its source is given up on the client's
side alone, while the source is asked. The times of both ends are measured by hand, between
containers and with the real process; here the test says when the server notices.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import engine, jobs
from brain.testing import services
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from tests.core.broken_path_support import HANG, breaking
from tests.core.engine_support import Pause, Rig, make_rig

pytestmark = pytest.mark.anyio

WAITS = (
    "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
    "AND query LIKE '%%sync_checkpoints%%' AND datname = current_database()"
)


async def add(rig: Rig) -> UUID:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        return await jobs.enqueue(
            conn, "sync", {"source_id": str(rig.source_id)}, str(uuid4()), clock=rig.clock
        )


async def state(rig: Rig, job_id: UUID, wanted: str) -> str | None:
    """Wait until the job is in this state; its error."""
    async with asyncio.timeout(HANG):
        while True:
            now, error = await rig.one("SELECT state, last_error FROM jobs WHERE id = %s", job_id)
            if now == wanted:
                return None if error is None else str(error)
            await asyncio.sleep(0.01)


async def test_the_next_sync_runs_when_the_server_has_noticed(tmp_path: Path) -> None:
    """Meanwhile another source is synced, and in the end nothing was written twice."""
    with temporary_database(services.database_url()) as url:
        async with (
            make_rig(url) as cut,
            make_rig(url) as other,
            breaking(url, tmp_path, 8) as (proxy, used),
        ):
            cut.add("a")
            cut.add("b")
            other.add("c")
            # its clock is not the one of the worker's environment (``cut``'s): a second read
            # would look older than the first and be taken for a kept answer (M12-104)
            other.backend.at_one_moment = True
            asked = Pause()
            cut.connector.hooks["changes"] = asked
            store = FakeContentStore(used.connection)
            env = dataclasses.replace(cut.env, connect=used.connection, store=store)
            stop = asyncio.Event()
            proxy.follow(b"sync_checkpoints WHERE source_id = $1 FOR UPDATE")
            lost = await add(cut)
            worker = asyncio.create_task(engine.run_worker(env, stop, poll_seconds=0.01))
            try:
                async with asyncio.timeout(HANG):
                    await asked.reached.wait()
                    proxy.break_followed()
                    asked.release()  # the source answers, and the sync goes on
                assert await state(cut, lost, "failed") == "OperationalError"
                after = await add(cut)  # as the scheduler does
                async with asyncio.timeout(HANG):
                    while await cut.one(WAITS) == 0:
                        await asyncio.sleep(0.01)
                await state(other, await add(other), "succeeded")
                assert await cut.one("SELECT state FROM jobs WHERE id = %s", after) == "running"
                assert await other.sees("c")
                proxy.server_notices()
                await state(cut, after, "succeeded")
                stop.set()
                async with asyncio.timeout(HANG):
                    await worker
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            assert [status for _, status, _ in await cut.runs()] == ["failed", "succeeded"]
            for item in ("a", "b"):
                assert await cut.sees(item)
                assert [kind for kind, _ in await cut.changes(item)] == ["added"]
                assert len(await cut.revisions(item)) == 1
