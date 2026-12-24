"""A world for ``GET /read/{asset_id}`` (M10-4): a database of the test's own, the content store it
is given (the real S3 stand-in, or the fake), the real extract job, and ``create_app`` over a store
that records every request. Synthetic data only.

``alice`` holds what every item is granted to unless a test says otherwise; ``eve`` nothing of it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx

from brain.api.app import create_app
from brain.config import Settings
from brain.core.catalog import assets, evidence
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.content_store import ContentStore
from brain.extraction.extractor import Extractor
from brain.extraction.html_extractor import HtmlExtractor
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.records import Blobs
from brain.extraction.text_extractors import CodeExtractor, TextExtractor
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.read_support import WIDE_LIMITS, CountingFactory, Reads
from tests.api.run_support import CountingAuthenticator, connections_to
from tests.extraction.job_support import Adapter
from tests.extraction.job_support import World as Extraction

READERS = "github:team/readers"
OTHERS = "github:team/others"
CAPTURED = datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC)
PLAIN = "text/plain; charset=utf-8"
FAKE = "application/x-brain-fake"
"""The media type of the fake extractor's format here: not text, so it has no lines."""
KEYS = ["format", "warnings", "evidence", "results", "more", "status", "next", "missing"]


class Recorder:
    """The store the app gets: it can only get. Every request is recorded, and waits for ``gate``
    if there is one. ``failure`` is raised instead of an answer."""

    def __init__(self, inner: Blobs) -> None:
        self.inner = inner
        self.gets: list[str] = []
        self.gate: asyncio.Event | None = None
        self.failure: Exception | None = None
        self.inside = 0
        self.peak = 0

    async def get(self, key: str, /) -> bytes:
        self.gets.append(key)
        self.inside += 1
        self.peak = max(self.peak, self.inside)
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.failure is not None:
                raise self.failure
            return await self.inner.get(key)
        finally:
            self.inside -= 1


@dataclass(frozen=True)
class Item:
    asset: UUID
    revision_id: UUID
    revision: str
    source: UUID
    key: str  # the content hash


def fake(*lines: str) -> bytes:
    """Input of the fake extractor."""
    return ("\n".join(lines) + "\n").encode()


@dataclass
class ItemWorld:
    extraction: Extraction
    store: Recorder
    reads: Reads
    factory: CountingFactory
    source: UUID = field(default=UUID(int=0))

    async def new_source(self, *, complete: bool | None = True, enabled: bool = True) -> UUID:
        """A source whose latest pass was complete, partial, or none at all."""
        made = await self.extraction.source(enabled=enabled)
        if complete is not None:
            await self.execute(
                "INSERT INTO coverage_sources (source_id, partial, finished_at) "
                "VALUES (%s, %s, now())",
                made,
                not complete,
            )
        return made

    async def execute(self, sql: str, *params: object) -> None:
        await self.extraction.execute(sql, *params)

    async def item(
        self,
        name: str = "item",
        content: bytes = b"one\ntwo\n",
        media_type: str | None = PLAIN,
        *,
        revision: str | None = None,
        source: UUID | None = None,
        groups: Sequence[str] = (READERS,),
        status: str = "fetched",
        linked: bool = True,
        title: str | None = None,
        path: str | None = None,
        collection: UUID | None = None,
        extract: bool = False,
        age: timedelta = timedelta(0),
    ) -> Item:
        """One change of the item ``name``: a new revision that becomes the current one."""
        source = source or self.source
        revision = revision or f"rev-{uuid4().hex}"
        link = f"https://example.test/{name.replace(' ', '-')}" if linked else None
        key = ""
        if status == "fetched":
            key = (
                await self.extraction.store.put(content, "application/octet-stream")
            ).content_hash
            observed = RevisionInput(
                revision,
                content_hash=key,
                media_type=media_type,
                canonical_url=link,
                fetched_at=CAPTURED,
            )
        else:
            observed = RevisionInput(revision, crawl_status=status, reason="denied")
        change = Change(
            source,
            name,
            "added",
            f"{revision}-{uuid4().hex}",
            path=path or f"docs/{name}",
            title=title or f"Title {name}",
            canonical_url=link,
            collection_id=collection,
            revision=observed,
        )
        async with self.extraction.connect() as conn:
            done = await assets.apply_change(conn, change)
        assert done.asset_id is not None
        assert done.revision_id is not None
        await self.grant(done.asset_id, *groups, age=age)
        if extract:
            await self.extract(source)
        return Item(done.asset_id, done.revision_id, revision, source, key)

    async def grant(
        self, asset: UUID, *groups: str, status: str = "known", age: timedelta = timedelta(0)
    ) -> None:
        async with self.extraction.connect() as conn:
            await evidence.record(conn, asset, status, groups, datetime.now(UTC) - age)

    async def extract(self, source: UUID | None = None, *adapters: Extractor) -> None:
        """Run the extract job with the text adapters and the fake one (or ``adapters``)."""
        chosen = adapters or (
            TextExtractor(),
            CodeExtractor(),
            MarkdownExtractor(),
            HtmlExtractor(),
            Adapter(essences=(FAKE,)),
        )
        await self.extraction.run(source or self.source, *chosen)

    async def get(
        self,
        asset: object,
        who: str = "alice",
        *,
        sources: str | None = None,
        token: str | None = None,
        **params: str,
    ) -> httpx.Response:
        return await self.reads.get(
            f"/read/{asset}",
            token or self.reads.token("user", who),
            sources=sources,
            params=params,
        )

    async def body(self, item: Item, **params: str) -> dict[str, Any]:
        """A 200 for ``alice``, its fixed parts checked."""
        response = await self.get(item.asset, **params)
        assert response.status_code == 200, response.text
        return checked(response)

    async def text(self, item: Item, **params: str) -> str:
        body = await self.body(item, **params)
        assert body["status"] == "ok", body["status"]
        (result,) = body["results"]
        content = result["content"]
        assert isinstance(content, str)
        return content

    async def pieces(self, item: Item, limit: int, **params: str) -> list[str]:
        """Every piece, each read at the revision cited by the first."""
        found: list[str] = []
        sent = dict(params)
        while True:
            body = await self.body(item, limit=str(limit), **sent)
            (result,) = body["results"]
            found.append(result["content"])
            if body["next"] is None:
                return found
            sent |= {"revision": result["citation"]["revision"], "start": str(body["next"])}


def checked(response: httpx.Response) -> dict[str, Any]:
    body: dict[str, Any] = response.json()
    assert list(body) == KEYS
    assert response.headers["Cache-Control"] == "no-store"
    assert (body["format"], body["evidence"]) == (1, "untrusted")
    assert body["more"] is (body["next"] is not None)
    assert type(body["missing"]) is list
    if body["status"] == "revision_unavailable":
        assert body["results"] == []
        return body
    (result,) = body["results"]
    if body["status"] != "ok":
        assert (result["content"], result["citation"]["anchor"]) == (None, None)
        assert (body["next"], body["missing"]) == (None, [])
    return body


@asynccontextmanager
async def item_world(
    url: str, store: ContentStore | None = None, **settings: Any
) -> AsyncIterator[ItemWorld]:
    """``create_app`` on the database at ``url``. Without ``store`` it is the fake one."""
    extraction = Extraction(url)
    if store is not None:
        extraction.store = store  # type: ignore[assignment]
    recorder = Recorder(extraction.store)
    mapping = FakeMappingProvider(direct={"alice": [READERS], "eve": [OTHERS]})
    fake_identity = FakeAuthenticator()
    counting = CountingAuthenticator(fake_identity)
    factory = CountingFactory(connections_to(url))
    app = create_app(
        Settings(**{**WIDE_LIMITS, **settings}),
        {},
        authenticator=counting,
        mapping_provider=mapping,
        connections=factory,
        store=recorder,
    )
    made = ItemWorld(extraction, recorder, Reads(app, fake_identity, counting), factory)
    made.source = await made.new_source()
    yield made
