"""A world for ``GET /search`` (M10-3): one database behind ``create_app``, and the clients of
``search`` with scripted transports, an OpenSearch node and a Zoekt. Synthetic data only.

The scripted node and Zoekt answer every search with all they hold, whatever the filter asked for:
what a run may see is decided by the platform, on the catalog.
"""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx

from brain.api.app import create_app
from brain.api.search_engines import SearchEngines
from brain.config import Settings
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from brain.testing.postgres import temporary_database
from tests.api.read_support import WIDE_LIMITS, CountingFactory, Reads
from tests.api.run_support import CountingAuthenticator, connections_to
from tests.search import code_support as c
from tests.search import query_support as q
from tests.search.support import ALICE, World, lines

EVE = "github:user/eve"
SEARCH = "/search"
CAPTURED = datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC)


def people() -> FakeMappingProvider:
    """``alice`` holds what every synthetic item is granted to; ``eve`` holds nothing of it."""
    return FakeMappingProvider(direct={"alice": [ALICE], "eve": [EVE]})


@dataclass(frozen=True)
class Item:
    asset: UUID
    revision: UUID
    source_revision: str
    source: UUID


@dataclass
class SearchWorld:
    world: World
    code: c.CodeWorld
    node: q.Node
    documents: q.Tapped = field(init=False)
    files: q.Tapped = field(init=False)
    matches: list[dict[str, Any]] = field(default_factory=list)
    listed: dict[str, str] = field(default_factory=dict)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    reads: Reads = field(init=False)
    factory: CountingFactory = field(init=False)
    engines: SearchEngines = field(init=False)

    def __post_init__(self) -> None:
        self.documents = q.Tapped(lambda request: self.node(request))
        self.files = q.Tapped(self._zoekt)

    def _zoekt(self, request: httpx.Request) -> httpx.Response:
        found = c.listing(self.listed) if request.url.path == "/api/list" else None
        return httpx.Response(200, json=found or c.answer(*self.matches))

    @property
    def requests(self) -> list[q.Exchange]:
        return [*self.documents.exchanges, *self.files.exchanges]

    async def source(self, *, complete: bool | None = True) -> UUID:
        """An enabled source whose latest pass was complete, partial, or none at all."""
        made = await self.code.source()
        await self.note(made, complete)
        return made

    async def note(self, source: UUID, complete: bool | None) -> None:
        await self.world.execute("DELETE FROM coverage_sources WHERE source_id = %s", source)
        if complete is not None:
            await self.world.execute(
                "INSERT INTO coverage_sources (source_id, partial, finished_at) "
                "VALUES (%s, %s, now())",
                source,
                not complete,
            )

    async def item(self, asset: UUID) -> Item:
        rows = await self.world.rows(
            "SELECT r.id, r.source_revision, a.source_id FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
            asset,
        )
        revision, source_revision, source = rows[0]
        await self.world.execute(
            "UPDATE asset_revisions SET fetched_at = %s WHERE id = %s", CAPTURED, revision
        )
        return Item(asset, revision, source_revision, source)

    async def unlink(self, asset: UUID) -> None:
        """Leave the item without any link, so that no answer can cite it."""
        for table, column in (("assets", "id"), ("asset_revisions", "asset_id")):
            await self.world.execute(
                f"UPDATE {table} SET canonical_url = NULL WHERE {column} = %s", asset
            )

    async def page(
        self,
        source: UUID,
        name: str,
        *,
        title: str | None = None,
        linked: bool = True,
        chunk: int = 0,
    ) -> Item:
        """A document the scripted node finds, after those made before it."""
        asset = await self.world.add(source, name, lines("stored text"), title=title)
        if linked:
            await self.world.execute(
                "UPDATE assets SET canonical_url = %s WHERE id = %s",
                f"https://example.test/{asset}",
                asset,
            )
        made = await self.item(asset)
        self.node.revisions[asset] = made.revision
        self.candidates.append(q.candidate(asset, made.revision, chunk))
        self.node.keyword = q.found(self.candidates)
        return made

    async def repository(
        self, source: UUID, files: dict[str, bytes], **chunks: Any
    ) -> dict[str, Item]:
        """A repository the scripted Zoekt finds: ``chunks`` by the file's stem give the match,
        ``by name`` for a path-only one."""
        repo = len(self.listed) + 1
        await self.code.repository(source, repo, {n.encode(): v for n, v in files.items()})
        await self.code.run(source, c.scripted())
        snapshot = await self.code.newest(source, repo)
        assert snapshot is not None
        name = c.repository_name(source, repo)
        self.listed[name] = snapshot
        rows = await self.world.rows(
            "SELECT id, path FROM assets WHERE source_id = %s ORDER BY path", source
        )
        made: dict[str, Item] = {}
        for asset, path in rows:
            short = str(path).removeprefix("acme/widgets/")
            if short in files:
                found = chunks.get(short.split(".")[0], c.chunk(b"needle\n"))
                self.matches.append(c.file_match(name, snapshot, short, found))
                made[short] = await self.item(asset)
        return made

    async def search(
        self,
        text: str | None = "needle",
        who: str = "alice",
        *,
        sources: str | None = None,
        token: str | None = None,
        **params: str,
    ) -> httpx.Response:
        sent = params if text is None else {"query": text, **params}
        return await self.reads.get(
            SEARCH,
            token or self.reads.token("user", who),
            sources=sources,
            params=sent,
        )

    async def answer(
        self, text: str = "needle", who: str = "alice", **params: Any
    ) -> dict[str, Any]:
        response = await self.search(text, who, **params)
        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        found: dict[str, Any] = response.json()
        return found


def assets_of(body: dict[str, Any]) -> list[str]:
    return [result["asset"] for result in body["results"]]


def names(items: Iterable[Item]) -> list[str]:
    return [str(item.asset) for item in items]


@asynccontextmanager
async def search_world(database: str | None = None, **settings: Any) -> AsyncIterator[SearchWorld]:
    """``create_app`` with the scripted engines on a migrated database: its own, or ``database``."""
    with (
        temporary_database(services.database_url())
        if database is None
        else contextlib.nullcontext(database) as url,
        tempfile.TemporaryDirectory(prefix="search-") as name,
    ):
        world, code = World(url), c.CodeWorld(url, Path(name))
        code.store = world.store
        made = SearchWorld(world, code, q.Node(world.alias, space=None))
        documents = OpenSearchClient(world.settings, made.documents)
        zoekt = ZoektClient(code.settings(), made.files)
        made.engines = engines = SearchEngines(documents, world.alias, None, zoekt)
        fake = FakeAuthenticator()
        counting = CountingAuthenticator(fake)
        made.factory = CountingFactory(connections_to(url))
        app = create_app(
            Settings(**{**WIDE_LIMITS, **settings}),
            {},
            authenticator=counting,
            mapping_provider=people(),
            connections=made.factory,
            engines=engines,
        )
        made.reads = Reads(app, fake, counting)
        try:
            yield made
        finally:
            await documents.aclose()
            await zoekt.aclose()
