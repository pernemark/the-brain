"""A search index or an embedding service that does not answer, while the worker carries out what an
operator asked for (``docs/work/M13-33.md``, amendment of 2026-12-25, point 2): ``unavailable``
and the step ``unknown``, never ``error``. Real PostgreSQL and OpenSearch; the service goes away
at a set request. Synthetic data only.

Mutations: each of ``IndexUnavailable`` and ``EmbeddingsUnavailable`` left as ``error``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.core.embeddings import EmbeddingsFailed
from brain.search.opensearch_client import OpenSearchClient
from brain.testing.fake_embedder import FakeEmbedder
from brain.worker import rebuild_index
from tests.worker.request_support import CHECK, REBUILD, Site, report

pytestmark = pytest.mark.anyio

NO_SERVICE: dict[str, Any] = {
    "embeddings_endpoint": "http://127.0.0.1:1",  # nothing listens there
    "embeddings_model": "m",
    "embeddings_model_version": "1",
    "embeddings_dimension": 8,
    "embeddings_max_attempts": 1,
}
UNAVAILABLE = ("unknown", "unavailable", None)


@pytest.fixture
async def site(own_database_url: str, tmp_path: Path) -> AsyncIterator[Site]:
    made = Site(own_database_url, tmp_path)
    await made.identities()
    try:
        yield made
    finally:
        await made.world.drop_indexes()


class Outage(httpx.AsyncBaseTransport):
    """The real transport until the request that ``goes`` picks; from it on nothing answers."""

    def __init__(self, goes: Callable[[httpx.Request], Awaitable[bool]]) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.goes = goes
        self.away = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.away = self.away or await self.goes(request)
        if self.away:
            raise httpx.ConnectError("synthetic", request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def reads_the_texts(monkeypatch: pytest.MonkeyPatch, site: Site) -> None:
    """The worker reads the extracted texts where the world has put them."""
    monkeypatch.setattr(rebuild_index, "S3ContentStore", lambda *parts: site.world.store)


def takes_away(monkeypatch: pytest.MonkeyPatch, goes: Callable[..., Awaitable[bool]]) -> Outage:
    outage = Outage(goes)
    monkeypatch.setattr(
        rebuild_index, "OpenSearchClient", lambda settings: OpenSearchClient(settings, outage)
    )
    return outage


async def always(request: httpx.Request) -> bool:
    return True


async def writing(request: httpx.Request) -> bool:
    """Before the switch: the first documents of the new index."""
    return request.url.path == "/_bulk"


def after_the_switch(passing: int) -> Callable[[httpx.Request], Awaitable[bool]]:
    """``passing`` requests after that of the switch are answered."""
    seen: list[int] = []

    async def goes(request: httpx.Request) -> bool:
        if seen:
            seen.append(1)
            return len(seen) > passing + 1
        if (request.method, request.url.path) == ("POST", "/_aliases"):
            seen.append(1)
        return False

    return goes


async def carried(site: Site, step: dict[str, Any], **fields: Any) -> tuple[str | None, Any]:
    number = await site.ask(step)
    async with site.loop(**fields):
        found = await site.ended(number)
    return found.failed_code, report(found)


async def test_a_check_without_the_search_index(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.indexed_source()
    takes_away(monkeypatch, always)
    assert await carried(site, CHECK) == ("unavailable", UNAVAILABLE)


async def test_a_check_does_not_ask_the_embedding_service(site: Site) -> None:
    await site.indexed_source()
    code, (outcome, _, found) = await carried(site, CHECK, **NO_SERVICE)
    assert (code, outcome, found["state"]) == (None, "done", "stale")


async def test_a_rebuild_without_the_search_index_keeps_the_old_one(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    await site.indexed_source()
    old = await site.world.index()
    takes_away(monkeypatch, writing)
    assert await carried(site, REBUILD) == ("unavailable", UNAVAILABLE)
    assert await site.world.index() == old  # it answers again, with the old index


async def test_a_rebuild_without_the_embedding_service_keeps_the_old_index(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads_the_texts(monkeypatch, site)
    source = await site.world.source()
    await site.world.add(source, "one")  # with text, so that there is something to embed
    await site.world.run(source)
    old = await site.world.index()
    assert await carried(site, REBUILD, **NO_SERVICE) == ("unavailable", UNAVAILABLE)
    assert (await site.world.index(), await site.world.indexes()) == (old, [old])


@pytest.mark.parametrize(
    "passing", [0, 1], ids=["at the question for the alias", "with an old index to delete"]
)
async def test_the_search_index_goes_after_the_switch(
    site: Site, monkeypatch: pytest.MonkeyPatch, passing: int
) -> None:
    await site.indexed_source()
    old = await site.world.index()
    takes_away(monkeypatch, after_the_switch(passing))
    assert await carried(site, REBUILD) == ("unavailable", UNAVAILABLE)
    assert await site.world.index() != old  # the new one is live already


async def test_after_the_switch_with_no_old_index_it_is_incomplete(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await site.world.source()
    await site.world.add(source, "one", link=None)
    takes_away(monkeypatch, after_the_switch(1))
    code, (outcome, _, found) = await carried(site, REBUILD)
    assert (code, outcome) == ("incomplete", "failed")
    assert (found["replaced"], found["catch_up_failed"]) == (0, 1)


class Leaving(FakeEmbedder):
    away = False

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        if self.away:
            raise EmbeddingsFailed("unavailable")
        return await super().embed_batch(texts, purpose)


@pytest.mark.parametrize(
    ("to_embed", "code", "failed"),
    [(True, "incomplete", 1), (False, None, 0)],
    ids=["something to embed", "nothing to embed"],
)
async def test_the_embedding_service_goes_after_the_switch(
    site: Site, monkeypatch: pytest.MonkeyPatch, to_embed: bool, code: str | None, failed: int
) -> None:
    reads_the_texts(monkeypatch, site)
    source = await site.indexed_source()
    embedder = Leaving()
    monkeypatch.setattr(rebuild_index, "HttpEmbedder", lambda settings: embedder)

    async def switched(request: httpx.Request) -> bool:
        if (request.method, request.url.path) == ("POST", "/_aliases"):
            embedder.away = True
            if to_embed:  # what came while the new index was built
                await site.world.add(source, "three")  # with text
        return False  # the search index stays

    takes_away(monkeypatch, switched)
    found_code, (_, _, found) = await carried(site, REBUILD, **NO_SERVICE)
    assert (found_code, found["catch_up_failed"]) == (code, failed)
