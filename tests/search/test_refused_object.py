"""One object that the store refuses for good keeps no other item of its source out of the search
(``docs/work/M12-95.md`` criterion 4).

Real PostgreSQL, OpenSearch and object store, with the real worker and its ``sync``, ``reconcile``,
``extract`` and ``index`` jobs; the source is the fake connector, and the store refuses the bytes
that a test names. No job is started by hand but the first: what is found was queued by the last
attempt. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from brain.core import engine
from brain.core.content_store import BlobRef, ContentStoreUnavailable
from brain.core.job_registry import JobHandler
from brain.core.s3_content_store import S3ContentStore
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.postgres import temporary_database
from tests.core.engine_support import Rig, make_rig
from tests.core.test_run_sweep_live import WAIT, Offset, enqueue, job_of, until
from tests.extraction.job_support import document
from tests.search.lost_support import LostWorld

pytestmark = pytest.mark.anyio

ITEMS = [f"item-{n}" for n in range(6)]
BAD, LATE = ITEMS[1], ITEMS[4]
LAST = 5


def word(item: str) -> str:
    """The one word of the new text of ``item``."""
    return f"heron{item[-1]}"


class Picky(S3ContentStore):
    """Refuses the bytes of ``refused``."""

    refused: frozenset[bytes] = frozenset()

    async def put(self, data: bytes, media_type: str) -> BlobRef:
        if data in self.refused:
            raise ContentStoreUnavailable
        return await super().put(data, media_type)


@dataclasses.dataclass
class Whole:
    rig: Rig
    world: LostWorld
    store: Picky
    clock: Offset

    async def queued(self) -> list[str]:
        rows = await self.rig.rows(
            "SELECT kind FROM jobs WHERE kind NOT IN ('sync', 'reconcile') ORDER BY kind"
        )
        return [row[0] for row in rows]

    async def found(self) -> dict[str, bool]:
        """Which items their new word finds."""
        answer = {}
        for item in ITEMS:
            asset = str((await self.rig.asset(item))[0])
            answer[item] = await self.world.found(word(item)) == {asset}
        return answer

    @contextlib.asynccontextmanager
    async def working(self) -> AsyncIterator[None]:
        """The worker with the two pipeline jobs that lead to a hit."""
        env = self.world.env
        client = OpenSearchClient(self.world.settings)
        extra = (
            JobHandler(
                extract_job.JOB_KIND,
                extract_job.build_handler(env, Extractors((self.world.adapter,))),
                extract_job.JOB_AFTER,
            ),
            JobHandler(
                index_job.JOB_KIND,
                index_job.build_handler(env, None, client),
                index_job.JOB_AFTER,
            ),
        )
        stop = asyncio.Event()
        task = asyncio.create_task(
            engine.run_worker(self.rig.env, stop, extra=extra, clock=self.clock, poll_seconds=0.01)
        )
        try:
            yield
        finally:
            stop.set()
            await asyncio.wait_for(task, WAIT)
            await client.aclose()


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


@pytest.fixture
async def whole(url: str, tmp_path: Path) -> AsyncIterator[Whole]:
    """Six items, extracted and indexed with their first text, and changed at the source since."""
    world = LostWorld(url, tmp_path / "secrets")
    try:
        async with make_rig(url) as rig:
            store = Picky(world.store_settings(world.bucket), lambda: world.connect())
            world.blobs = store
            rig.env = dataclasses.replace(rig.env, store=store)
            for item in ITEMS:
                rig.add(item, document(f"egret{item[-1]}"))
            await rig.sync()
            await world.heal(rig.source_id)
            made = Whole(rig, world, store, Offset())
            assert await made.found() == dict.fromkeys(ITEMS, False)
            for item in ITEMS:
                rig.backend.change(item, document(word(item)))
            yield made
    finally:
        world.backdoor.drop_bucket()
        await world.drop_indexes()


@pytest.mark.parametrize("kind", ["sync", "reconcile"])
async def test_the_other_items_are_found_after_the_last_attempt(whole: Whole, kind: str) -> None:
    """A second object is taken by the third attempt only. Red on main. Mutations: nothing queued by
    the last attempt, or something by an earlier one."""
    whole.store.refused = frozenset(document(word(item)) for item in (BAD, LATE))
    job = await enqueue(whole.rig, kind, f"{kind}:refused", whole.clock)
    async with whole.working():
        for attempt in range(1, LAST + 1):

            async def ended(attempt: int = attempt) -> bool:
                now = await job_of(whole.rig, job)
                return now.attempts == attempt and now.state in ("failed", "dead")

            await until(ended)
            if attempt < LAST:
                assert await whole.queued() == []
            if attempt == 2:
                whole.store.refused = frozenset({document(word(BAD))})
            whole.clock.shift += timedelta(hours=1)  # the wait before the next attempt is over

        async def followed() -> bool:
            states = await whole.rig.rows(
                "SELECT state FROM jobs WHERE kind IN (%s, %s)",
                extract_job.JOB_KIND,
                index_job.JOB_KIND,
            )
            return len(states) == 2 and all(state == "succeeded" for (state,) in states)

        await until(followed)
    assert (await job_of(whole.rig, job)).state == "dead"
    assert await whole.queued() == sorted([extract_job.JOB_KIND, index_job.JOB_KIND])
    assert await whole.found() == {item: item != BAD for item in ITEMS}
    assert await whole.world.found("egret1") == {str((await whole.rig.asset(BAD))[0])}
