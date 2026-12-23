"""The ``reindex`` job over the document index (M12-4 criteria 1-6, 8-11 and 13): real PostgreSQL
and OpenSearch, the fake embedder, synthetic content."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from brain.core import jobs, worker
from brain.permissions import collection_states
from brain.search import index_job, index_locks, index_rebuild, index_sweep, reindex_job
from brain.search.index_ledger import Conn
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy, IndexStale
from brain.search.zoekt_client import ZoektClient
from brain.testing.fake_embedder import FakeEmbedder
from tests.search import query_support as q
from tests.search import rebuild_support as r
from tests.search import reindex_support as s
from tests.search.support import BOB, Recording, World, bodies, lines

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-TEXT"


async def rows_of(world: World, table: str) -> list[tuple[Any, ...]]:
    return await world.rows(f"SELECT row_to_json(t)::text FROM {table} t ORDER BY 1")


async def test_every_document_comes_from_the_catalog(world: World) -> None:
    source = await world.source()
    await world.execute(
        "INSERT INTO sync_checkpoints (source_id, checkpoint, updated_at) "
        "VALUES (%s, '\"here\"', now())",
        source,
    )
    await world.execute(
        "INSERT INTO sync_runs (source_id, kind, started_at) VALUES (%s, 'incremental', now())",
        source,
    )
    kept = await world.add(source, "a.txt", lines("alpha", "beta"), title="A")
    gone = await world.add(source, "b.txt", lines("gamma"))
    embedder = FakeEmbedder()
    await world.run(source, embedder)
    first = await world.documents()
    index = await world.index()
    broken = f"{kept}:0"
    await world.call(
        "POST",
        f"/{index}/_update/{broken}?refresh=true",
        {"doc": {"body": "tampered", "perm_terms": ["u:github:user/mallory"]}},
    )
    await world.call("DELETE", f"/{index}/_doc/{gone}:0?refresh=true")
    damaged = await world.documents()
    before = [await rows_of(world, table) for table in ("sync_checkpoints", "sync_runs")]

    await world.run(source, embedder)
    assert await world.documents() == damaged  # the index job repairs none of it
    await s.reindex(world, source, embedder)

    assert await world.documents() == first
    assert [await rows_of(world, table) for table in ("sync_checkpoints", "sync_runs")] == before


async def test_orphans_are_swept_over_pages_and_other_sources_left(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(index_sweep, "PAGE", 3)
    source, other = await world.source(), await world.source()
    kept = [await world.add(source, f"k{n}", lines(f"kept {n}")) for n in range(4)]
    lost = [await world.add(source, f"l{n}", lines(f"lost {n}")) for n in range(3)]
    await world.add(other, "o", lines("other"))
    await world.run(source)
    await world.run(other)
    index = await world.index()
    documents = await world.documents()
    orphan = dict(documents[f"{kept[0]}:0"])
    never = uuid4()
    extra = {
        f"{never}:0": {**orphan, "asset_id": str(never)},
        f"{kept[0]}:1": {**orphan, "chunk": 1},
        f"{kept[1]}:7": {**documents[f"{kept[1]}:0"], "chunk": 7},
    }
    await q.put(world, index, extra)
    await world.execute(
        "DELETE FROM search_index_entries WHERE asset_id = ANY(%s)", lost
    )  # their documents stay, their assets are deleted before the job
    for number in range(3):
        await world.delete(source, f"l{number}")
    others = {key: doc for key, doc in documents.items() if doc["perm_source"] == str(other)}
    transport = Recording()

    await s.reindex(world, source, transport=transport)

    found = await world.documents()
    assert set(found) == {f"{asset}:0" for asset in kept} | set(others)
    assert {key: found[key] for key in others} == others
    assert sum(request.endswith("/_search") for request in transport.requests) >= 4


async def test_what_is_left_out(world: World) -> None:
    source = await world.source()
    live = await world.collection(source)
    retired = await world.collection(source)
    deleted = await world.add(source, "deleted", lines("one"))
    unfetched = await world.add(source, "unfetched", lines("two"))
    hidden = await world.add(source, "retired", lines("three"), collection=retired)
    changed = await world.add(source, "changed", lines("four"), collection=live)
    await world.run(source)
    old = (await world.of(changed))[0]["perm_terms"]
    await world.delete(source, "deleted")
    await world.add(source, "unfetched", status="denied", kind="changed")
    async with world.connect() as conn:
        assert await collection_states.retire(conn, retired)
    await world.grant(changed, (BOB,))

    await s.reindex(world, source)

    found = {doc["asset_id"] for doc in (await world.documents()).values()}
    assert found == {str(changed)}
    assert not {str(deleted), str(unfetched), str(hidden)} & found
    assert (await world.of(changed))[0]["perm_terms"] != old


async def test_missing_vectors_are_made(world: World) -> None:
    source = await world.source()
    asset = await world.add(source, "a", lines("alpha"))
    embedder = FakeEmbedder()
    embedder.fail_next("rejected")
    await world.run(source, embedder)
    assert "vector" not in (await world.of(asset))[0]
    await s.reindex(world, source, embedder)
    assert len((await world.of(asset))[0]["vector"]) == 64
    assert (await world.entries())[asset]["reason"] is None


class Probe(r.Hooked):
    """After each bulk request, the documents that searches find."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.seen: list[set[str]] = []
        self.written = False

        async def before(request: httpx.Request) -> None:
            if self.written:
                self.seen.append(set(await world.documents()))
            self.written = request.url.path == "/_bulk"

        super().__init__(before)


async def test_every_live_item_stays_findable(world: World) -> None:
    source = await world.source()
    for number in range(6):
        await world.add(source, f"a{number}", lines(f"text {number}"))
    forgotten = await world.add(source, "forgotten", lines("forgotten"))
    short = await world.add(source, "short", lines("x" * 3000, "y" * 3000))
    await world.run(source)
    before = set(await world.documents())
    assert len([key for key in before if key.startswith(str(short))]) > 1
    await world.execute("DELETE FROM search_index_entries WHERE asset_id = %s", forgotten)
    await world.execute("UPDATE search_index_entries SET chunks = 1 WHERE asset_id = %s", short)
    probe = Probe(world)

    await s.reindex(world, source, transport=probe)

    probe.seen.append(set(await world.documents()))
    assert probe.seen
    assert all(before <= found for found in probe.seen)


async def test_a_stopped_job_goes_on(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(index_job, "GROUP_CHUNKS", 1)
    source = await world.source()
    assets = [await world.add(source, f"a{n}", lines(f"text {n}")) for n in range(3)]
    await world.run(source, FakeEmbedder())
    job = await s.request(world, source)
    embedder = s.Texts()
    reads: list[str] = []
    real = world.store.get

    async def second_fails(content_hash: str) -> bytes:
        reads.append(content_hash)
        if len(reads) == 2:
            raise OSError("synthetic")
        return await real(content_hash)

    monkeypatch.setattr(world.store, "get", second_fails)
    with pytest.raises(OSError, match="synthetic"):
        await s.run(world, job, embedder)
    monkeypatch.setattr(world.store, "get", real)
    assert len(embedder.texts) == 1
    assert await s.marked(world, source) == 2
    left = [a for a in assets if (await world.entries())[a]["index_name"] == ""]
    number = assets.index(left[0])
    await world.add(source, f"a{number}", lines("newer text"), kind="changed")

    await s.run(world, job, embedder)

    assert len(embedder.texts) == len(set(embedder.texts)) == 3
    assert "newer text" in embedder.texts
    assert bodies(await world.of(left[0])) == ["newer text"]
    assert await s.marked(world, source) == 0


async def test_a_rebuild_holds_off_the_request(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    async with world.connect() as holder, index_locks.index_lock(holder, 5):
        with pytest.raises(IndexBusy):
            await s.request(world, source)
    assert await s.marked(world, source) == 0
    assert await s.queued(world) == []


async def test_marks_do_not_stop_a_rebuild(world: World) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    await s.request(world, source)
    assert (await r.check(world)).state == index_rebuild.PENDING
    await r.rebuild(world)
    assert (await r.check(world)).state == index_rebuild.OK


async def test_a_rebuild_holding_the_index_defers_the_documents(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    job = await s.request(world, source)
    transport = Recording()
    caplog.set_level(logging.INFO)
    async with world.connect() as holder, index_locks.index_lock(holder, 5):
        await s.run(world, job, transport=transport)
    assert transport.requests == []
    assert "index_deferred" in [record.getMessage() for record in caplog.records]


async def test_another_space_is_refused(world: World) -> None:
    source = await world.source()
    await world.add(source, "a", lines("alpha"))
    await world.run(source, FakeEmbedder())
    before = await world.documents()
    job = await s.request(world, source)
    transport, zoekt = Recording(), Recording()
    env = replace(
        world.env,
        settings=world.make_settings(
            zoekt_url="http://127.0.0.1:1", zoekt_spool_dir="/nonexistent"
        ),
    )
    with pytest.raises(IndexStale):
        await s.run(world, job, FakeEmbedder(32), transport, zoekt, env)
    assert zoekt.requests == []
    assert not any(request.startswith(("POST /_bulk", "PUT ")) for request in transport.requests)
    assert await world.documents() == before


async def test_the_mark_and_the_job_are_one_transaction(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)

    async def refused(conn: Conn, *args: Any, **values: Any) -> UUID:
        raise OSError("synthetic")

    monkeypatch.setattr(jobs, "enqueue", refused)
    with pytest.raises(OSError, match="synthetic"):
        await s.request(world, source)
    assert await s.marked(world, source) == 0


async def test_two_requests_and_an_index_job_between(world: World) -> None:
    source = await world.source()
    await world.add(source, "a", lines("alpha"))
    await world.run(source)
    first = await s.request(world, source)
    second = await s.request(world, source)
    assert first != second
    await world.run(source)
    documents = await world.documents()
    await s.run(world, first)
    await s.run(world, second)
    assert await world.documents() == documents
    assert await s.marked(world, source) == 0


@pytest.mark.parametrize("state", ["disabled", "removed"])
async def test_a_source_gone_after_the_request(world: World, state: str) -> None:
    source = await world.source()
    await world.add(source, "a")
    await world.run(source)
    job = await s.request(world, source)
    removed = ", removed_at = now()" if state == "removed" else ""
    await world.execute(f"UPDATE sources SET enabled = false{removed} WHERE id = %s", source)
    documents, zoekt = Recording(), Recording()
    env = replace(
        world.env,
        settings=world.make_settings(
            zoekt_url="http://127.0.0.1:1", zoekt_spool_dir="/nonexistent"
        ),
    )
    await s.run(world, job, None, documents, zoekt, env)
    assert documents.requests == []
    assert zoekt.requests == []


async def test_no_text_reaches_the_log_or_the_job(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    source = await world.source()
    await world.add(
        source,
        f"{CANARY}-path",
        lines(f"{CANARY} body"),
        title=f"{CANARY} title",
        principals=(f"github:user/{CANARY}",),
    )
    await world.run(source)
    job_id = await s.request(world, source)
    await world.execute("UPDATE jobs SET max_attempts = 1")
    caplog.set_level(logging.DEBUG)

    class Rejecting(Recording):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/_bulk":
                error = {"type": "x", "reason": CANARY}
                return httpx.Response(400, json={"error": error})
            return await super().handle_async_request(request)

    client = OpenSearchClient(world.settings, Rejecting())
    zoekt = ZoektClient(world.settings)
    handler = reindex_job.build_handler(world.env, None, client, zoekt)
    stop = asyncio.Event()
    running = asyncio.create_task(
        worker.run(world.connect, {"reindex": handler}, stop, poll_seconds=0.05)
    )

    async def dead() -> None:
        state = "SELECT state FROM jobs WHERE id = %s"
        while (await world.rows(state, job_id))[0][0] != "dead":
            await asyncio.sleep(0.05)

    try:
        await asyncio.wait_for(dead(), 30)
    finally:
        stop.set()
        await running
        await client.aclose()
        await zoekt.aclose()
    error = await world.rows("SELECT last_error FROM jobs WHERE id = %s", job_id)
    assert error == [("IndexRejected",)]
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert "reindex_started" in logged
    assert CANARY not in logged
