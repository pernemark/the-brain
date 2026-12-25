"""A connection that breaks while it is used is an outage for the worker: it goes on and does the
next job (M12-57 criterion 4, ``docs/work/M12-57.md``). Real PostgreSQL and OpenSearch; the client's
side ends at a chosen statement and the server knows nothing of it (``broken_path_support``), so the
session that was lost keeps its locks until the test lets the server notice. Synthetic data only.

The next job needs no lock of the lost session. The one that lost its connection is run again.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from brain.core import ingest
from brain.core.db import Database
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.extraction import extract_job
from brain.extraction.extractor import Extractors
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.fake_content_store import FakeContentStore
from brain.testing.postgres import temporary_database
from tests.connectors.web import known_support
from tests.connectors.web.crawl_support import html
from tests.core.broken_path_support import Working, breaking
from tests.extraction import job_support as extraction
from tests.search import support as search
from tests.search.locks_support import Observer

pytestmark = pytest.mark.anyio

KEY = 8_612_057
WORKER = "brain.core.worker"
LOCKS = (
    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
)


@pytest.fixture
def url() -> Iterator[str]:
    with temporary_database(services.database_url()) as made:
        yield made


@pytest.fixture
def observer(url: str) -> Iterator[Observer]:
    made = Observer(url)
    yield made
    made.close()


async def test_a_statement_of_a_job(url: str, observer: Observer, tmp_path: Path) -> None:
    pids: list[int] = []
    async with breaking(url, tmp_path) as (proxy, used):

        async def holds(job: Job) -> None:
            async with used.connection() as conn:
                await conn.execute("SELECT pg_advisory_lock(%s)", (KEY,))
                pids.append(conn.info.backend_pid)
                if len(pids) == 1:
                    proxy.break_at(b"lost here")
                await conn.execute("SELECT 'lost here'")
                await conn.execute("SELECT pg_advisory_unlock(%s)", (KEY,))

        async def other(job: Job) -> None:
            async with used.connection() as conn:
                await conn.execute("SELECT 1")

        working = Working(used)
        first, second = await working.add("holds"), await working.add("other")
        async with working.on(holds=holds, other=other):
            await working.is_now(second, "succeeded")
            lost = await working.job(first)
            assert (lost.state, lost.attempts, lost.last_error) == ("failed", 1, "OperationalError")
            assert not observer.free(KEY)  # the server does not know yet
            proxy.server_notices()
            await observer.gone(pids[0])
            working.later()
            assert (await working.is_now(first, "succeeded")).attempts == 2
        assert observer.free(KEY)


@pytest.mark.parametrize("delivered", [False, True], ids=["not sent", "without an answer"])
async def test_a_heartbeat(
    url: str, observer: Observer, tmp_path: Path, caplog: pytest.LogCaptureFixture, delivered: bool
) -> None:
    """One that reached the server without an answer holds the row of its job: the next heartbeat
    waits until the server has noticed, and then goes on."""
    async with breaking(url, tmp_path) as (proxy, used):
        go = asyncio.Event()

        async def long(job: Job) -> None:
            await go.wait()

        async def other(job: Job) -> None: ...

        working = Working(used)
        first, second = await working.add("long"), await working.add("other")
        async with working.on(long=long, other=other):
            await working.ticker.waits(1)
            before = (await working.job(first)).lease_until
            assert before is not None
            proxy.break_at(b"lease_until = greatest", delivered=delivered)
            working.clock.advance(20)
            with caplog.at_level(logging.WARNING, WORKER):
                working.ticker.tick()
                await working.ticker.waits(2)  # it goes on
            said = [record.message for record in caplog.records if record.name == WORKER]
            assert said == ["heartbeat failed"]
            assert (await working.job(first)).lease_until == before
            working.ticker.tick()
            if delivered:
                waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                waiting += "AND datname = current_database()"
                await observer.until(lambda: observer.one(waiting) == 1)
                proxy.server_notices()
            await working.ticker.waits(3)
            after = (await working.job(first)).lease_until
            assert after is not None
            assert after > before
            go.set()
            assert (await working.is_now(first, "succeeded")).attempts == 1
            await working.is_now(second, "succeeded")


@pytest.mark.parametrize(
    "text",
    [b"INSERT INTO content_objects", b"INSERT INTO extractions", b"INSERT INTO revision_ext"],
    ids=["the stored text", "the record", "the link"],
)
async def test_the_write_of_an_extract_job(url: str, tmp_path: Path, text: bytes) -> None:
    async with breaking(url, tmp_path) as (proxy, used):
        world = extraction.World(url)
        sources = [await world.source(), await world.source()]
        for source in sources:
            await world.add(source, "a", extraction.document(str(source)))
        world.store._connect = used.connection
        env = dataclasses.replace(world.env, connect=used.connection)
        handler = extract_job.build_handler(env, Extractors((extraction.Adapter(),)))
        working = Working(used)
        first, second = [await working.add("extract", source) for source in sources]
        proxy.break_at(text)
        async with working.on(extract=handler):
            await working.is_now(second, "succeeded")
            lost = await working.job(first)
            assert (lost.state, lost.attempts, lost.last_error) == ("failed", 1, "OperationalError")
            assert len(await world.links()) == 1
            proxy.server_notices()
            working.later()
            await working.is_now(first, "succeeded")
        assert [outcome for outcome, *_ in (await world.links()).values()] == ["extracted"] * 2
        assert await world.rows("SELECT count(*) FROM extractions") == [(2,)]
        assert await world.stalls() == {}


async def test_the_known_pages_of_a_web_sync(
    url: str, observer: Observer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They are read under the lock of the checkpoint, before the site is asked for anything."""
    async with (
        breaking(url, tmp_path) as (proxy, used),
        known_support.engine(url, monkeypatch, {"/": html("/a"), "/a": html(title="A")}) as web,
    ):
        await web.sync()
        before, runs = await web.change_log(), "SELECT status FROM sync_runs ORDER BY started_at"
        web.w.reset_requests()
        store = FakeContentStore(used.connection)
        env = dataclasses.replace(web.env, connect=used.connection, store=store)

        async def sync(job: Job) -> None:
            await ingest.sync(env, job)

        async def other(job: Job) -> None: ...

        working = Working(used)
        first, second = await working.add("sync", web.source_id), await working.add("other")
        proxy.break_at(b'COLLATE "C"')
        async with working.on(sync=sync, other=other):
            await working.is_now(second, "succeeded")
            lost = await working.job(first)
            assert (lost.state, lost.last_error) == ("failed", "KnownItemsUnavailable")
            assert web.w.asked() == []
            assert await web.rows(runs) == [("succeeded",), ("failed",)]
            proxy.server_notices()
            working.later()
            await working.is_now(first, "succeeded")
        assert web.w.asked()
        assert await web.live() == {"/", "/a"}
        once = [(name, "changed") for name, _ in before]  # as after every sync that reads them
        assert await web.change_log() == before + once


# --- the document index ---------------------------------------------------------------------------


class Indexing:
    """The ``index`` jobs of a world on ``used``, and the numbers of the bulk calls they sent."""

    def __init__(self, world: search.World, used: Database) -> None:
        self.sent = search.Recording()
        self.client = OpenSearchClient(world.settings, self.sent)
        store = search.Store(used.connection)
        store._objects = world.store._objects
        env = Env(world.settings, used.connection, store, lambda: datetime.now(UTC))
        self.handler = index_job.build_handler(env, None, self.client)

    def numbers(self) -> list[int]:
        """The number of each bulk call that wrote whole documents, in their order."""
        found = []
        for request, body in zip(self.sent.requests, self.sent.bodies, strict=True):
            if request == "POST /_bulk":
                actions: list[dict[str, Any]] = [json.loads(line) for line in body.splitlines()]
                (number,) = {action["index"]["version"] for action in actions if "index" in action}
                found.append(number)
        return found


@pytest.fixture
async def world(url: str) -> AsyncIterator[search.World]:
    """A catalog and an index alias of this test alone."""
    made = search.World(url)
    yield made
    await made.drop_indexes()


async def two_sources(world: search.World) -> list[UUID]:
    sources = [await world.source(), await world.source()]
    for source in sources:
        await world.add(source, "a", search.lines(f"text of {source}"))
    return sources


@pytest.mark.parametrize("made", [True, False], ids=["the source's lock", "the create lock"])
async def test_a_lock_of_the_index_that_is_given_back(
    world: search.World, observer: Observer, tmp_path: Path, made: bool
) -> None:
    """The first lock that is given back is the last work of a job when the index is there, and the
    job ends well; when the job has just made the index, its work is still to come. Its session
    keeps every lock until the server has noticed. A job of another source needs none of them."""
    async with breaking(world.connect.url, tmp_path) as (proxy, used):
        sources = await two_sources(world)
        if made:
            await world.run(await world.source())
        indexing, working = Indexing(world, used), Working(used)
        first, second = [await working.add("index", source) for source in sources]
        proxy.break_at(b"pg_advisory_unlock")
        async with working.on(index=indexing.handler):
            await working.is_now(second, "succeeded")
            assert proxy.broken.is_set()
            assert (await working.job(first)).state == ("succeeded" if made else "failed")
            assert observer.one(LOCKS) == (2 if made else 3)  # the index lock, shared, is one
            proxy.server_notices()
            await observer.until(lambda: observer.one(LOCKS) == 0)
            await world.add(sources[0], "b", search.lines("another"))
            await working.is_now(await working.add("index", sources[0]), "succeeded")
        await indexing.client.aclose()
        assert len(await world.documents()) == 3
        assert observer.one(LOCKS) == 0


async def test_what_a_new_connection_writes_has_a_new_number(
    world: search.World, tmp_path: Path
) -> None:
    """The connection breaks after a bulk call, before its entries are written. No call is sent
    again with its number: the next attempt holds the lock anew and takes a higher one (M12-75).
    Mutation: ``next_version`` gives the assets the number that they had."""
    async with breaking(world.connect.url, tmp_path) as (proxy, used):
        sources = await two_sources(world)
        indexing, working = Indexing(world, used), Working(used)
        first, second = [await working.add("index", source) for source in sources]
        proxy.break_at(b"INSERT INTO search_index_entries")
        async with working.on(index=indexing.handler):
            await working.is_now(second, "succeeded")
            lost = await working.job(first)
            assert (lost.state, lost.attempts, lost.last_error) == ("failed", 1, "OperationalError")
            assert len(indexing.numbers()) == 2  # one for each job
            proxy.server_notices()
            working.later()
            await working.is_now(first, "succeeded")
        await indexing.client.aclose()
        numbers = indexing.numbers()
        assert len(numbers) == 3
        assert numbers == sorted(set(numbers))
        assert len(await world.documents()) == 2
