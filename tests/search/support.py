"""A world for the index job: its own database, the fake store and embedder, a real OpenSearch.

Each world uses an alias with a random suffix and deletes its indexes afterwards. Synthetic data
only. Database and OpenSearch URLs come from the ``BRAIN_TEST_*`` variables (loopback).
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from brain.config import Settings
from brain.core.catalog import assets, evidence, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.extraction import extraction_store
from brain.extraction.anchors import LineAnchor
from brain.extraction.document import Document, Element
from brain.extraction.document_codec import encode
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.extraction.result import ExtractionResult
from brain.search import index_job
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.fake_content_store import FakeContentStore

PLAIN = "text/plain"
ALICE = "github:user/alice"
BOB = "github:user/bob"


def lines(*texts: str) -> Document:
    """A ``lines`` document with one text element per argument."""
    elements = tuple(
        Element("text", LineAnchor(number, number), None, text)
        for number, text in enumerate(texts, start=1)
    )
    return Document("lines", elements)


def job(source: UUID) -> Job:
    now = datetime.now(UTC)
    body = {"source_id": str(source), "run_id": str(uuid4())}
    return Job(
        uuid4(), "index", body, json.dumps(body), "running", 1, 5, now, "w", now, None, now, now
    )


class Recording(httpx.AsyncBaseTransport):
    """The real transport, recording ``METHOD path`` of every request."""

    def __init__(self) -> None:
        self.inner = httpx.AsyncHTTPTransport()
        self.requests: list[str] = []
        self.bodies: list[bytes] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(f"{request.method} {request.url.path}")
        self.bodies.append(request.content)
        return await self.inner.handle_async_request(request)

    def deleted(self) -> list[str]:
        """The documents that the bulk requests delete, in their order."""
        sent = (
            json.loads(line)
            for request, body in zip(self.requests, self.bodies, strict=True)
            if request == "POST /_bulk"
            for line in body.splitlines()
        )
        return [action["delete"]["_id"] for action in sent if "delete" in action]

    def swept(self) -> bool:
        """Whether an index job read the documents of its source, to compare or to sweep them."""
        return any(request.endswith("/_search") for request in self.requests)

    async def aclose(self) -> None:
        await self.inner.aclose()


class Store(FakeContentStore):
    def __init__(self, connect: Any) -> None:
        super().__init__(connect)
        self.gets: list[str] = []

    async def get(self, content_hash: str) -> bytes:
        self.gets.append(content_hash)
        return await super().get(content_hash)


class Connections:
    def __init__(self, url: str) -> None:
        self.url = url
        self.open = 0
        self.peak = 0

    @contextlib.asynccontextmanager
    async def __call__(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        self.open += 1
        self.peak = max(self.peak, self.open)
        try:
            async with await psycopg.AsyncConnection.connect(self.url) as conn:
                yield conn
        finally:
            self.open -= 1


class World:
    def __init__(self, database_url: str) -> None:
        self.url = services.require(services.OPENSEARCH_URL).rstrip("/")
        self.connect = Connections(database_url)
        self.store = Store(self.connect)
        self.alias = f"t-{uuid4().hex[:16]}"
        self.settings = self.make_settings()
        self.skew = timedelta()

    def make_settings(self, **values: Any) -> Settings:
        base: dict[str, Any] = {
            "search_url": self.url,
            "search_index": self.alias,
            "search_index_replicas": 0,
        }
        return Settings(**{**base, **values})

    async def counted(self) -> list[str]:
        """What an index job sends beside its two reads when there is nothing to write (M12-75)."""
        index = await self.index()
        return [f"POST /{index}/_refresh", f"POST /{index}/_count"]

    @property
    def env(self) -> Env:
        return Env(self.settings, self.connect, self.store, lambda: datetime.now(UTC) + self.skew)

    # --- the catalog ---------------------------------------------------------------------------

    async def source(self, *, enabled: bool = True) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert(
                conn, name=f"s-{uuid4().hex}", connector_type="fake", enabled=enabled
            )
        return made.id

    async def collection(self, source: UUID) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert_collection(conn, source, uuid4().hex)
        return made.id

    async def add(
        self,
        source: UUID,
        external_id: str,
        document: Document | None = None,
        *,
        title: str | None = None,
        path: str | None = None,
        status: str = "fetched",
        link: str | None = "extracted",
        kind: str = "added",
        collection: UUID | None = None,
        principals: tuple[str, ...] | None = (ALICE,),
    ) -> UUID:
        """Apply one change, its extraction link and its evidence; the asset id."""
        revision = uuid4().hex
        content = f"{external_id} {revision}".encode()
        if status == "fetched":
            ref = await self.store.put(content, PLAIN)
            observed = RevisionInput(revision, content_hash=ref.content_hash, media_type=PLAIN)
        else:
            observed = RevisionInput(revision, crawl_status=status, reason="denied")
        change = Change(
            source,
            external_id,
            kind,
            revision,
            path=path or external_id,
            title=title,
            revision=observed,
            collection_id=collection,
        )
        async with self.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        if status == "fetched" and link is not None:
            assert done.revision_id is not None
            await self.link(done.asset_id, done.revision_id, document, link)
        if principals is not None:
            await self.grant(done.asset_id, principals)
        return done.asset_id

    async def link(
        self, asset: UUID, revision: UUID, document: Document | None, outcome: str
    ) -> None:
        """Write the link as the extract job does, through the M07-2 store."""
        row = await self.rows("SELECT content_hash FROM asset_revisions WHERE id = %s", revision)
        content_hash = row[0][0]
        record_id = None
        if outcome != "no_extractor":
            result_hash = None
            reason = "corrupt" if outcome == "failed" else None
            if outcome == "extracted":
                made = ExtractionResult(
                    content_hash, PLAIN, "fake", "1", document or lines(f"text of {asset}")
                )
                stored = await self.store.put(encode(made), EXTRACTION_MEDIA_TYPE)
                result_hash = stored.content_hash
            key = extraction_store.RecordKey(content_hash, PLAIN, "fake", "1")
            async with self.connect() as conn:
                record = await extraction_store.insert(
                    conn,
                    key,
                    extraction_store.Limits(1, 1),
                    reason=reason,
                    result_hash=result_hash,
                )
            record_id = record.id
        pending = extraction_store.Pending(revision, asset, content_hash, PLAIN, None)
        async with self.connect() as conn:
            await extraction_store.write_link(
                conn, pending, selection="fake@1", outcome=outcome, extraction_id=record_id
            )

    async def delete(self, source: UUID, external_id: str) -> None:
        change = Change(source, external_id, "deleted", uuid4().hex, path=external_id)
        async with self.connect() as conn:
            await assets.apply_change(conn, change)

    async def grant(
        self,
        asset: UUID,
        principals: tuple[str, ...],
        status: str = "known",
        age: timedelta = timedelta(seconds=5),
    ) -> UUID:
        async with self.connect() as conn:
            made = await evidence.record(conn, asset, status, principals, datetime.now(UTC) - age)
        return made.id

    async def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.connect() as conn:
            return await (await conn.execute(sql.encode(), params)).fetchall()

    async def execute(self, sql: str, *params: object) -> None:
        async with self.connect() as conn:
            await conn.execute(sql.encode(), params)

    async def entries(self) -> dict[UUID, dict[str, Any]]:
        columns = (
            "asset_id, source_id, revision_id, link_outcome, extraction_id, evidence_id, "
            "terms_layout, index_name, chunks, reason"
        )
        names = columns.split(", ")
        found = await self.rows(f"SELECT {columns} FROM search_index_entries")
        return {row[0]: dict(zip(names, row, strict=True)) for row in found}

    # --- the job -------------------------------------------------------------------------------

    async def run(
        self,
        source: UUID,
        embedder: Embedder | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        client = OpenSearchClient(self.settings, transport)
        try:
            await index_job.build_handler(self.env, embedder, client)(job(source))
        finally:
            await client.aclose()

    # --- the index, read directly --------------------------------------------------------------

    async def call(self, method: str, path: str, body: Any = None) -> httpx.Response:
        async with httpx.AsyncClient(base_url=self.url, trust_env=False, timeout=60) as client:
            return await client.request(method, path, json=body)

    async def indexes(self) -> list[str]:
        answer = await self.call("GET", f"/_cat/indices/{self.alias}*?format=json")
        return sorted(row["index"] for row in answer.json()) if answer.status_code == 200 else []

    async def index(self) -> str:
        """The one index behind the alias."""
        (name,) = (await self.call("GET", f"/_alias/{self.alias}")).json()
        return str(name)

    async def refresh(self) -> None:
        """Make every write so far visible to searches and counts."""
        answer = await self.call("POST", f"/{self.alias}*/_refresh")
        assert answer.status_code == 200, answer.text

    async def documents(self, index: str | None = None) -> dict[str, dict[str, Any]]:
        """``_id`` -> ``_source`` of every document of the alias (or of ``index``)."""
        name = index or self.alias
        await self.call("POST", f"/{name}/_refresh")
        found: dict[str, dict[str, Any]] = {}
        after: list[Any] | None = None
        while True:
            query: dict[str, Any] = {"size": 2000, "sort": [{"asset_id": "asc"}, {"chunk": "asc"}]}
            if after is not None:
                query["search_after"] = after
            answer = await self.call("POST", f"/{name}/_search", query)
            if answer.status_code == 404:
                return {}
            hits = answer.json()["hits"]["hits"]
            if not hits:
                return found
            found.update({hit["_id"]: hit["_source"] for hit in hits})
            after = hits[-1]["sort"]

    async def of(self, asset: UUID) -> list[dict[str, Any]]:
        """The documents of ``asset`` in chunk order."""
        docs = [d for d in (await self.documents()).values() if d["asset_id"] == str(asset)]
        return sorted(docs, key=lambda d: d["chunk"])

    async def drop_indexes(self) -> None:
        for name in await self.indexes():
            await self.call("DELETE", f"/{name}")


def bodies(documents: Iterable[dict[str, Any]]) -> list[str]:
    return [document["body"] for document in documents]
