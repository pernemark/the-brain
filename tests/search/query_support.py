"""Searching a world's index (M08-4): the published index, recorded and scripted transports.

M08-3's job names its index without a generation (``docs/work/M08-9.md`` 1), which the query
refuses. :func:`publish` copies it into a generation index and moves the alias, as the rebuild
will; it does nothing once the job itself names a generation. Synthetic data only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import httpx

from brain.core.embeddings import Embedder, EmbeddingSpace
from brain.core.principals import Subject, parse_principal
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope
from brain.search import index_mapping_policy as mapping
from brain.search.document_search import DocumentResults, search_documents
from brain.search.opensearch_client import OpenSearchClient
from tests.search.support import ALICE, BOB, World

DAY = Freshness(86_400)
ANY = EmbeddingSpace("fake-hash", "1", 8, "", "")
GENERATION = "-g20261222135959a1b2c3"


def generation(alias: str, space: EmbeddingSpace | None = None) -> str:
    return mapping.index_name(alias, space) + GENERATION


async def publish(world: World, space: EmbeddingSpace | None = None) -> str:
    """The alias's index, as a generation of its space."""
    (old,) = map(str, (await world.call("GET", f"/_alias/{world.alias}")).json())
    if mapping.is_current_index(world.alias, None if space is None else space.key, old):
        return old
    new = generation(world.alias, space)
    await create(world, new, space)
    copy = {"source": {"index": old}, "dest": {"index": new}}
    await world.call("POST", f"/{old}/_refresh")
    copied = await world.call("POST", "/_reindex?refresh=true", copy)
    assert copied.status_code == 200, copied.text
    assert copied.json()["failures"] == []
    await point(world, new)
    await world.call("DELETE", f"/{old}")
    return new


async def create(world: World, name: str, space: EmbeddingSpace | None = None) -> None:
    made = await world.call("PUT", f"/{name}", mapping.index_body(space, 0))
    assert made.status_code == 200, made.text


async def point(world: World, *names: str) -> None:
    """Make the alias name exactly ``names``."""
    actions: list[dict[str, Any]] = [{"remove": {"index": "*", "alias": world.alias}}]
    actions += [{"add": {"index": name, "alias": world.alias}} for name in names]
    moved = await world.call("POST", "/_aliases", {"actions": actions})
    assert moved.status_code == 200, moved.text


async def put(world: World, index: str, documents: dict[str, dict[str, Any]]) -> None:
    """Write ``documents`` (``_id`` to source) straight into ``index``."""
    parts: list[str] = []
    for doc_id, source in documents.items():
        parts += [json.dumps({"index": {"_index": index, "_id": doc_id}}), json.dumps(source)]
    async with httpx.AsyncClient(base_url=world.url, trust_env=False, timeout=60) as client:
        answer = await client.post(
            "/_bulk?refresh=true",
            content="\n".join(parts) + "\n",
            headers={"Content-Type": "application/x-ndjson"},
        )
    assert answer.json()["errors"] is False, answer.text


def person(*principals: str) -> Subject:
    return Subject("user", "someone", [parse_principal(value) for value in principals])


def alice() -> Subject:
    return person(ALICE)


def bob() -> Subject:
    return person(BOB)


def scope(subject: Subject, *sources: UUID) -> EffectiveScope:
    return EffectiveScope(frozenset(sources), subject.principals, narrowed=False)


@dataclass
class Exchange:
    method: str
    path: str
    sent: bytes
    received: bytes

    @property
    def request(self) -> Any:
        return json.loads(self.sent)

    @property
    def answer(self) -> Any:
        return json.loads(self.received)


class Tapped(httpx.AsyncBaseTransport):
    """The real transport, or ``handler`` in its place, keeping every request and its answer."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response] | None = None) -> None:
        self.inner = httpx.AsyncHTTPTransport() if handler is None else httpx.MockTransport(handler)
        self.exchanges: list[Exchange] = []
        self.after: Callable[[Exchange], None] = lambda _: None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        received = await response.aread()
        done = Exchange(request.method, request.url.path, request.content, received)
        self.exchanges.append(done)
        self.after(done)
        return httpx.Response(response.status_code, content=received)

    async def aclose(self) -> None:
        await self.inner.aclose()

    def of(self, suffix: str) -> list[Exchange]:
        return [done for done in self.exchanges if done.path.endswith(suffix)]

    @property
    def searches(self) -> list[Exchange]:
        return self.of("/_search")

    @property
    def vector_searches(self) -> list[Exchange]:
        return [done for done in self.searches if "knn" in done.request["query"]]

    def candidates(self) -> list[tuple[str, int]]:
        return [
            (hit["_source"]["asset_id"], hit["_source"]["chunk"])
            for done in self.searches
            for hit in done.answer["hits"]["hits"]
        ]


async def find(
    world: World,
    text: Any,
    *sources: UUID,
    who: Subject | None = None,
    limit: Any = 10,
    freshness: Freshness = DAY,
    embedder: Embedder | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    conn: Any = None,
) -> DocumentResults:
    """One search of the world's alias, on a connection of its own unless one is given."""
    subject = who or alice()
    client = OpenSearchClient(world.settings, transport)
    try:
        async with world.connect() as own:
            return await search_documents(
                conn or own,
                subject,
                scope(subject, *sources),
                text,
                limit=limit,
                freshness=freshness,
                client=client,
                alias=world.alias,
                embedder=embedder,
            )
    finally:
        await client.aclose()


def ids(results: DocumentResults) -> list[UUID]:
    return [hit.asset.id for hit in results.hits]


# --- a scripted node ----------------------------------------------------------------------------


def candidate(asset: UUID, revision: UUID, chunk: int = 0) -> dict[str, Any]:
    source = {"asset_id": str(asset), "chunk": chunk, "revision_id": str(revision)}
    return {"_id": f"{asset}:{chunk}", "_score": 1.0, "_source": source}


def found(entries: Iterable[Any]) -> dict[str, Any]:
    return {
        "timed_out": False,
        "_shards": {"total": 1, "successful": 1, "skipped": 0, "failed": 0},
        "hits": {"max_score": None, "hits": list(entries)},
    }


@dataclass
class Node:
    """Answers a search of ``alias``: the mapping, the two candidate lists, and for a multi-get
    the documents of ``revisions`` with a body that names the asset and chunk."""

    alias: str
    keyword: Any = field(default_factory=lambda: found([]))
    vector: Any = field(default_factory=lambda: found([]))
    revisions: dict[UUID, UUID] = field(default_factory=dict)
    space: EmbeddingSpace | None = ANY
    mget: Callable[[dict[str, Any]], Any] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = generation(self.alias, self.space)
        if request.url.path == f"/{self.alias}/_mapping":
            meta = {"mappings": {"_meta": mapping.index_meta(self.space)}}
            return httpx.Response(200, json={name: meta})
        body = json.loads(request.content)
        if request.url.path == f"/{name}/_mget":
            answer = (self.mget or self.documents)(body)
        else:
            assert request.url.path == f"/{name}/_search"
            answer = self.vector if "knn" in body["query"] else self.keyword
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, json=answer)

    def documents(self, body: dict[str, Any]) -> dict[str, Any]:
        docs = []
        for wanted in body["docs"]:
            asset, chunk = wanted["_id"].split(":")
            source = {
                "anchors": [f"lines={int(chunk) + 1}"],
                "asset_id": asset,
                "body": f"text of {chunk}",
                "chunk": int(chunk),
                "revision_id": str(self.revisions.get(UUID(asset))),
            }
            docs.append({"_id": wanted["_id"], "found": True, "_source": source})
        return {"docs": docs}


async def revision_of(world: World, asset: UUID) -> UUID:
    rows = await world.rows("SELECT current_revision_id FROM assets WHERE id = %s", asset)
    return UUID(str(rows[0][0]))
