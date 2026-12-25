"""Two holders of an index lock at work at once (M12-75, M12-76): the session of the first ends
between two of its steps, the second does its whole work, and then the first goes on.

As ``tests/core/lost_lock_support.py``, but without a limit in seconds: a second holder that waited
for the first would be ``IndexBusy``, so its test is red. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from typing import Any, Final
from uuid import UUID, uuid4

import httpx

from brain.core.catalog import assets
from brain.core.catalog.assets import Change
from brain.core.embeddings import Embedder
from brain.extraction import extraction_store
from brain.extraction.document_codec import encode
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.extraction.result import ExtractionResult
from brain.search import index_locks, index_purge
from brain.search.opensearch_client import OpenSearchClient
from tests.core.lost_lock_support import Gate, advisory
from tests.search import query_support as q
from tests.search import reindex_support as s
from tests.search.rebuild_support import Hooked
from tests.search.support import PLAIN, World, lines

BULK: Final = "POST /_bulk"
_HOLDER: Final = (
    "SELECT l.pid FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
    "WHERE d.datname = current_database() AND l.granted AND "
)


def is_bulk(request: httpx.Request) -> bool:
    return request.url.path == "/_bulk"


class Held(Hooked):
    """The real transport; the first ``wanted`` request waits at ``gate`` before it is sent."""

    def __init__(self, wanted: Callable[[httpx.Request], bool] = is_bulk) -> None:
        self.gate = Gate()

        async def before(request: httpx.Request) -> None:
            if wanted(request):
                await self.gate()

        super().__init__(before)

    @property
    def bulks(self) -> int:
        return self.requests.count(BULK)


async def end_session(world: World, lock: UUID | int) -> None:
    """End the one session that holds ``lock``, a source's or one of ``index_locks``; it is gone
    when this returns."""
    key = lock if isinstance(lock, int) else index_locks.lock_key(lock)
    holders = _HOLDER + advisory(key)
    (holder,) = await world.rows(holders)
    assert await world.rows("SELECT pg_terminate_backend(%s, 60000)", holder[0]) == [(True,)]
    assert await world.rows(holders) == []


@asynccontextmanager
async def lost(
    world: World, lock: UUID | int, first: Coroutine[Any, Any, Any], gate: Gate
) -> AsyncIterator[asyncio.Task[Any]]:
    """Inside the block ``first`` stands at ``gate`` and its session is gone, which it does not
    know. After the block it has ended; its outcome is the task's."""
    task = asyncio.create_task(first)
    reached = asyncio.create_task(gate.reached.wait())
    try:
        await asyncio.wait({task, reached}, return_when=asyncio.FIRST_COMPLETED)
        assert gate.reached.is_set(), f"the first ended before its gate: {task}"
        await end_session(world, lock)
        yield task
        gate.release()
        await asyncio.wait({task})
    finally:
        gate.release()
        reached.cancel()
        task.cancel()
        await asyncio.gather(task, reached, return_exceptions=True)


def ended_as(task: asyncio.Task[Any]) -> str:
    """The class name of the error that ended ``task``, or ``none``."""
    error = task.exception()
    return "none" if error is None else type(error).__name__


# --- the holders ---------------------------------------------------------------------------------


async def purge(
    world: World,
    source: UUID,
    asset: UUID,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """The document part of a purge of ``asset``."""
    client = OpenSearchClient(world.settings, transport)
    try:
        async with (
            world.connect() as conn,
            index_purge.source_documents(world.env, conn, client, source, "fake") as writer,
        ):
            assert writer is not None
            await index_purge.remove(writer, [asset])
    finally:
        await client.aclose()


async def work(
    world: World,
    kind: str,
    source: UUID,
    asset: UUID,
    transport: httpx.AsyncBaseTransport | None = None,
    embedder: Embedder | None = None,
) -> None:
    """One whole ``index`` or ``reindex`` job or purge."""
    if kind == "index":
        await world.run(source, embedder, transport)
    elif kind == "reindex":
        await s.reindex(world, source, embedder, transport)
    else:
        await purge(world, source, asset, transport)


# --- the catalog ---------------------------------------------------------------------------------


async def set_title(world: World, asset: UUID, title: str) -> None:
    await world.execute("UPDATE assets SET title = %s WHERE id = %s", title, asset)


async def link_of(world: World, asset: UUID) -> tuple[str, UUID | None]:
    ((outcome, extraction),) = await world.rows(
        "SELECT l.outcome, l.extraction_id FROM revision_extractions l "
        "JOIN assets a ON a.current_revision_id = l.revision_id WHERE a.id = %s",
        asset,
    )
    return outcome, extraction


async def set_link(world: World, asset: UUID, outcome: str, extraction: UUID | None) -> None:
    await world.execute(
        "UPDATE revision_extractions SET outcome = %s, extraction_id = %s WHERE revision_id = "
        "(SELECT current_revision_id FROM assets WHERE id = %s)",
        *(outcome, extraction, asset),
    )


async def set_text(world: World, asset: UUID, *texts: str) -> None:
    """Another extractor's text of the same revision, under an extraction record of its own."""
    ((content_hash,),) = await world.rows(
        "SELECT r.content_hash FROM asset_revisions r "
        "JOIN assets a ON a.current_revision_id = r.id WHERE a.id = %s",
        asset,
    )
    version = uuid4().hex[:12]
    made = ExtractionResult(content_hash, PLAIN, "fake", version, lines(*texts))
    stored = await world.store.put(encode(made), EXTRACTION_MEDIA_TYPE)
    key = extraction_store.RecordKey(content_hash, PLAIN, "fake", version)
    async with world.connect() as conn:
        record = await extraction_store.insert(
            conn,
            key,
            extraction_store.Limits(1, 1),
            reason=None,
            result_hash=stored.content_hash,
        )
    await set_link(world, asset, "extracted", record.id)


async def bring_back(world: World, source: UUID, external_id: str) -> None:
    """The deleted item is there again, unchanged."""
    change = Change(source, external_id, "added", uuid4().hex, path=external_id)
    async with world.connect() as conn:
        assert (await assets.apply_change(conn, change)).kind == "restored"


# --- what is there afterwards --------------------------------------------------------------------


async def versions(world: World) -> dict[str, int]:
    """``_id`` -> ``_version`` of every document."""
    await world.refresh()
    query = {"size": 10_000, "version": True, "_source": False}
    answer = await world.call("POST", f"/{world.alias}/_search", query)
    return {hit["_id"]: hit["_version"] for hit in answer.json()["hits"]["hits"]}


async def state(world: World, source: UUID, *words: str) -> dict[str, Any]:
    """The documents with their versions, the entries, and what a search for each word shows."""
    found: dict[str, Any] = {
        "documents": await world.documents(),
        "versions": await versions(world),
    }
    found["entries"] = await world.entries()
    for word in words:
        hits = (await q.find(world, word, source)).hits
        found[word] = [(hit.asset.id, [p.snippet for p in hit.passages]) for hit in hits]
    return found


class AsMain(httpx.AsyncBaseTransport):
    """The real transport; it takes the versions out of each bulk request, as main sent them."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if is_bulk(request):
            parts = [json.loads(line) for line in request.content.splitlines()]
            for part in parts:
                for verb in ("index", "delete"):
                    if set(part) == {verb}:
                        part[verb].pop("version", None)
                        part[verb].pop("version_type", None)
            body = "".join(json.dumps(part) + "\n" for part in parts).encode()
            headers = {"Content-Type": "application/x-ndjson"}
            request = httpx.Request("POST", request.url, content=body, headers=headers)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()
