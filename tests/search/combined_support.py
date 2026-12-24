"""A world for the search over documents and code (M08-6): one database, the real OpenSearch and
the real Zoekt with its indexer. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import httpx

from brain.core.embeddings import Embedder
from brain.core.principals import Subject
from brain.extraction.document import Document
from brain.permissions.permission_policy import Freshness
from brain.search.combined_search import SearchHit, SearchResults, search
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from tests.search import query_support as q
from tests.search.code_bulk import Shard, shard
from tests.search.code_support import CodeWorld
from tests.search.support import World, lines


class Both:
    """The documents of ``world`` and the code of ``code``, over one catalog."""

    def __init__(self, world: World, code: CodeWorld) -> None:
        self.world = world
        self.code = code
        code.store = world.store

    async def document(self, asset: UUID, document: Document) -> None:
        """Link ``document`` to the current revision of a file, as the extract job does."""
        await self.world.link(asset, await q.revision_of(self.world, asset), document, "extracted")

    async def files(
        self,
        source: UUID,
        repo: int,
        files: dict[str, bytes],
        shown: set[str] | None = None,
        *,
        documents: bool = False,
    ) -> Shard:
        """A repository on the real Zoekt, those in ``shown`` (all by default) granted to alice.
        With ``documents``, each file's text is extracted too."""
        made = await shard(self.code, source, repo, files, files if shown is None else shown)
        if documents:
            for path, asset in made.assets.items():
                await self.document(asset, lines(files[path].decode()))
        return made

    async def index(self, *sources: UUID, embedder: Embedder | None = None) -> None:
        for source in sources:
            await self.world.run(source, embedder)
        await q.publish(self.world, None if embedder is None else embedder.space)

    async def serve(self, *shards: Shard) -> None:
        for source in {made.source for made in shards}:
            held = {f"r{made.repo}": made.snapshot for made in shards if made.source == source}
            await self.code.until(source, held)

    async def search(
        self,
        text: Any,
        *sources: UUID,
        who: Subject | None = None,
        limit: Any = 50,
        freshness: Freshness = q.DAY,
        embedder: Embedder | None = None,
        documents: httpx.AsyncBaseTransport | None = None,
        code: httpx.AsyncBaseTransport | None = None,
        asking: Mapping[str, Any] | None = None,
        **zoekt: Any,
    ) -> SearchResults:
        """``asking``: further arguments of ``search`` itself; ``zoekt``: settings."""
        subject = who or q.alice()
        opensearch = OpenSearchClient(self.world.settings, documents)
        client = ZoektClient(self.code.settings(**zoekt), code)
        try:
            async with self.world.connect() as conn:
                return await search(
                    conn,
                    subject,
                    q.scope(subject, *sources),
                    text,
                    limit=limit,
                    freshness=freshness,
                    documents=opensearch,
                    alias=self.world.alias,
                    embedder=embedder,
                    code=client,
                    **(asking or {}),
                )
        finally:
            await opensearch.aclose()
            await client.aclose()


def ids(found: SearchResults) -> list[UUID]:
    return [hit.facts.asset.id for hit in found.hits]


def texts(hit: SearchHit) -> list[str]:
    return [piece.text for piece in hit.pieces]


def path_of(hit: SearchHit) -> str:
    return hit.facts.asset.path


class Changed(httpx.AsyncBaseTransport):
    """The real transport, with the answer of each request passed through ``change``."""

    def __init__(self, change: Callable[[httpx.Request, Any], Any]) -> None:
        self.inner = q.Tapped()
        self.change = change

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        return httpx.Response(response.status_code, json=self.change(request, response.json()))

    async def aclose(self) -> None:
        await self.inner.aclose()


def line_requests(tapped: q.Tapped) -> list[str]:
    """The queries of the requests that asked for lines."""
    return [
        done.request["Q"]
        for done in tapped.of("/api/search")
        if done.request["Opts"].get("ChunkMatches")
    ]
