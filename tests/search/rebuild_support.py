"""Run the rebuild and the check of a world (M08-9). Synthetic data only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from brain.core.embeddings import Embedder
from brain.search import index_rebuild
from brain.search.opensearch_client import OpenSearchClient
from tests.search.support import World


async def no_sleep(seconds: float) -> None:
    del seconds


async def rebuild(
    world: World,
    embedder: Embedder | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    grace: float = 0,
    lock_wait: float = 5,
    sleep: Callable[[float], Awaitable[object]] = no_sleep,
) -> index_rebuild.RebuildReport:
    client = OpenSearchClient(world.settings, transport)
    try:
        return await index_rebuild.rebuild(
            world.env, embedder, client, lock_wait=lock_wait, grace=grace, sleep=sleep
        )
    finally:
        await client.aclose()


async def check(
    world: World,
    embedder: Embedder | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> index_rebuild.CheckReport:
    await world.refresh()
    client = OpenSearchClient(world.settings, transport)
    try:
        return await index_rebuild.check(world.env, embedder, client)
    finally:
        await client.aclose()


class Hooked(httpx.AsyncBaseTransport):
    """The real transport; ``before`` sees each request first and may act or answer for it."""

    def __init__(self, before: Callable[[httpx.Request], Awaitable[httpx.Response | None]]) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.before = before
        self.requests: list[str] = []
        self.sent: list[Any] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        self.sent.append(request.content)
        answered = await self.before(request)
        return answered or await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()
