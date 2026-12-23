"""A world for the bound on searches that hold a connection (M10-13). Synthetic data only.

``create_app`` with its own connection pool on a database of the test's own. Both engines are local
stand-ins that record which request entered them (its request id) and then wait for
:attr:`Bounded.gate`, so a test decides when a slow engine answers. Nothing here sleeps.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from brain.api.app import create_app
from brain.api.search_engines import SearchEngines
from brain.core.log import request_id_var
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.fake_identity import FakeAuthenticator
from brain.testing.postgres import temporary_database
from tests.api.read_support import CountingFactory, Reads, pool_settings
from tests.api.run_support import CountingAuthenticator
from tests.api.search_support import Item, SearchWorld, people
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.support import World


@dataclass
class Gauge:
    """The searches with a request in either engine right now, and the most there were."""

    active: list[str] = field(default_factory=list)
    peak: int = 0


class Held(httpx.AsyncBaseTransport):
    """``handler`` behind a gate. ``entered`` holds the request id of every request made."""

    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        gate: asyncio.Event,
        gauge: Gauge,
    ) -> None:
        self.handler = handler
        self.gate = gate
        self.gauge = gauge
        self.entered: list[str] = []
        self.failing = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        asked = request_id_var.get() or ""
        self.entered.append(asked)
        self.gauge.active.append(asked)
        self.gauge.peak = max(self.gauge.peak, len(set(self.gauge.active)))
        try:
            await self.gate.wait()
            await asyncio.sleep(0)  # let another search in here, if one can be
            if self.failing:
                raise httpx.ConnectError("synthetic engine failure")
            response = self.handler(request)
            return httpx.Response(response.status_code, content=await response.aread())
        finally:
            self.gauge.active.remove(asked)


@dataclass
class Bounded:
    reads: Reads
    client: httpx.AsyncClient
    factory: CountingFactory  # around the app's own pool
    gate: asyncio.Event
    documents: Held
    files: Held
    item: Item
    sent: int = field(default=0)

    @property
    def inside(self) -> set[str]:
        """The requests that have reached an engine so far."""
        return {*self.documents.entered, *self.files.entered}

    @property
    def peak(self) -> int:
        return self.documents.gauge.peak

    def headers(self, request_id: str | None = None, who: str = "alice") -> dict[str, str]:
        self.sent += 1
        return {
            "X-Request-ID": request_id or f"r{self.sent}",
            "Authorization": f"Bearer {self.reads.token('user', who)}",
        }

    async def search(
        self, request_id: str | None = None, text: str = "needle", who: str = "alice"
    ) -> httpx.Response:
        return await self.client.get(
            "/search", params={"query": text}, headers=self.headers(request_id, who)
        )

    async def related(self) -> httpx.Response:
        return await self.client.get(f"/related/{self.item.asset}", headers=self.headers())

    async def until(self, condition: Callable[[], bool]) -> None:
        """Wait, without sleeping for a set time, until ``condition`` holds."""
        async with asyncio.timeout(20):
            while not condition():
                await asyncio.sleep(0)


@asynccontextmanager
async def bounded_world(**settings: Any) -> AsyncIterator[Bounded]:
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="bound-") as name,
    ):
        world, code = World(url), c.CodeWorld(url, Path(name))
        code.store = world.store
        made = SearchWorld(world, code, q.Node(world.alias, space=None))
        source = await made.source()
        item = await made.page(source, "doc")
        gate = asyncio.Event()
        gauge = Gauge()
        documents = Held(made.node, gate, gauge)
        files = Held(made._zoekt, gate, gauge)
        opensearch = OpenSearchClient(world.settings, documents)
        zoekt = ZoektClient(code.settings(), files)
        fake = FakeAuthenticator()
        counting = CountingAuthenticator(fake)
        app = create_app(
            pool_settings(url, Path(name), **settings),
            {},
            authenticator=counting,
            mapping_provider=people(),
            engines=SearchEngines(opensearch, world.alias, None, zoekt),
        )
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url="http://test") as client,
            ):
                reads = Reads(app, fake, counting)
                factory = CountingFactory(reads.config.connections)
                reads.configure(connections=factory)
                try:
                    yield Bounded(reads, client, factory, gate, documents, files, item)
                finally:
                    gate.set()
        finally:
            await opensearch.aclose()
            await zoekt.aclose()
