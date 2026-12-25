"""Requests of an operator that the worker carries out (M13-21): a catalog, an index and rows of
requests, and a search client that can be held. Real services, synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx

from brain.config import Settings
from brain.core import operator_requests, service_identities
from brain.core.catalog import source_removal
from brain.core.operator_requests import Request
from brain.search import index_rebuild
from brain.search.opensearch_client import OpenSearchClient
from brain.worker import request_steps
from tests.core.operator_request_support import ASKER, PERSON, put
from tests.search.support import World
from tests.worker.support import settings_for

BOUND = 60.0
REBUILD = {"action": "rebuild_index", "lock_wait_seconds": 60, "grace_seconds": 0}
CHECK = {"action": "check_index"}
REINDEX = {"action": "reindex"}


class Holding(httpx.AsyncBaseTransport):
    """The real transport, which stops at one request until ``go``, or for good when it is
    cancelled there. ``where``: ``before`` the first documents of a rebuild are written, or
    ``after`` its switch, with the answer not given yet."""

    def __init__(self, where: str, held: Callable[[], None]) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.where = where
        self.held = held
        self.go = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.where == "before" and request.url.path == "/_bulk" and not self.go.is_set():
            self.held()
            await self.go.wait()
        answer = await self.inner.handle_async_request(request)
        if self.where == "after" and request.method == "POST" and request.url.path == "/_aliases":
            self.held()
            await self.go.wait()
        return answer

    async def aclose(self) -> None:
        await self.inner.aclose()


class Site:
    """A world of the search with the requests of an operator."""

    def __init__(self, url: str, directory: Path) -> None:
        self.url = url
        self.directory = directory
        self.world = World(url)

    def settings(self, **fields: Any) -> Settings:
        search = {
            "search_url": self.world.url,
            "search_index": self.world.alias,
            "search_index_replicas": 0,
        }
        return settings_for(self.url, self.directory / "secrets", **{**search, **fields})

    def environment(self) -> dict[str, str]:
        return {
            "BRAIN_SEARCH_URL": self.world.url,
            "BRAIN_SEARCH_INDEX": self.world.alias,
            "BRAIN_SEARCH_INDEX_REPLICAS": "0",
        }

    async def identities(self) -> None:
        async with self.world.connect() as conn:
            for name in (ASKER, PERSON):
                await service_identities.upsert(conn, name)

    async def indexed_source(self, *names: str) -> UUID:
        source = await self.world.source()
        for name in names or ("one", "two"):
            await self.world.add(source, name, link=None)
        await self.world.run(source)
        await self.world.refresh()
        return source

    async def ask(self, step: dict[str, Any], source: UUID | None = None, **more: Any) -> int:
        """A queued request of the worker: confirmed by a person when its action needs one."""
        columns = {
            **{"performer": "worker", "steps": [step], "source_id": source},
            **{"settings_digest": None, "needs_person": step["action"] == "rebuild_index"},
            **more,
        }
        async with self.world.connect() as conn:
            return await put(conn, "queued", **columns)

    async def get(self, number: int) -> Request:
        async with self.world.connect() as conn:
            found = await operator_requests.get(conn, number)
        assert found is not None
        return found

    async def ended(self, number: int) -> Request:
        async with asyncio.timeout(BOUND):
            while (found := await self.get(number)).state not in ("done", "failed"):
                await asyncio.sleep(0.02)
        return found

    async def remove(self, source: UUID) -> None:
        async with self.world.connect() as conn:
            await source_removal.remove(conn, source)

    async def check(self) -> index_rebuild.CheckReport:
        client = OpenSearchClient(self.world.settings)
        try:
            return await index_rebuild.check(self.world.env, None, client)
        finally:
            await client.aclose()

    @contextlib.asynccontextmanager
    async def loop(self, **fields: Any) -> AsyncIterator[asyncio.Event]:
        """The worker's part without its engine. The event stops it."""
        stop = asyncio.Event()
        task = asyncio.create_task(request_steps.run(self.settings(**fields), stop))
        try:
            yield stop
        finally:
            stop.set()
            await asyncio.wait_for(task, BOUND)

    async def carried(self, *numbers: int) -> list[Request]:
        """These, carried out by a loop that starts now."""
        async with self.loop():
            return [await self.ended(number) for number in numbers]


def report(request: Request) -> tuple[str, str | None, Any]:
    """The outcome, the code and the report of the one step."""
    assert request.result is not None
    (step,) = request.result["steps"]
    return step["outcome"], step["code"], step["report"]


def unlike(name: str) -> str:
    return f"{name}-{uuid4().hex[:8]}"
