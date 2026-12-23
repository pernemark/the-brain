"""A world for the extract job: a database of the test's own, the fake store and fake adapters.

Synthetic data only. Database URLs come from the fixtures (standing rule 1).
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg

from brain.config import Settings
from brain.core.catalog import assets, sources
from brain.core.catalog.assets import Change
from brain.core.catalog.revisions import RevisionInput
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.extraction import extract_job
from brain.extraction.document import Document
from brain.extraction.extractor import ExtractionRequest, Extractor, Extractors
from brain.extraction.fake_extractor import FakeExtractor
from brain.extraction.result import ExtractionFailure
from brain.testing.fake_content_store import FakeContentStore

PLAIN = "text/plain"
OTHER = "text/x-other"
Hook = Callable[[], Coroutine[Any, Any, None]]


def selection(names: str, *, max_bytes: int | None = None, timeout_ms: int = 300_000) -> str:
    """The selection of the candidates ``names`` under the limits."""
    size = Settings().max_item_bytes if max_bytes is None else max_bytes
    return f"{names};limits={size}/{timeout_ms}"


def document(word: str) -> bytes:
    """Fake-extractor input for a one-block document that says ``word``."""
    return f"layout lines\nat lines=1\ntext {word}\n".encode()


class Adapter(FakeExtractor):
    """The fake with its own name, version and media types, counting its calls. ``hook`` runs
    once, during the first call: between the job's page read and its write."""

    def __init__(
        self,
        name: str = "fake",
        version: str = "1",
        essences: tuple[str, ...] = (PLAIN,),
        fails: str | None = None,
    ) -> None:
        self.name = name
        self.version = version
        self.media_types = frozenset(essences)
        self.fails = fails
        self.calls: list[bytes] = []
        self.hook: Hook | None = None

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        self.calls.append(request.content)
        if self.hook is not None:
            hook, self.hook = self.hook, None
            await hook()
        if self.fails is not None:
            return ExtractionFailure(self.fails)
        return await super().extract(request)


class Connections:
    """A connection provider that counts what is open at once."""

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


class CountingStore(FakeContentStore):
    def __init__(self, connect: Connections) -> None:
        super().__init__(connect)
        self.gets: list[str] = []

    async def get(self, content_hash: str) -> bytes:
        self.gets.append(content_hash)
        return await super().get(content_hash)


class World:
    def __init__(self, url: str) -> None:
        self.connect = Connections(url)
        self.store = CountingStore(self.connect)
        self.settings = Settings()

    @property
    def env(self) -> Env:
        return Env(self.settings, self.connect, self.store, lambda: datetime.now(UTC))

    async def source(self, *, enabled: bool = True) -> UUID:
        async with self.connect() as conn:
            made = await sources.upsert(
                conn, name=f"s-{uuid4().hex}", connector_type="fake", enabled=enabled
            )
        return made.id

    async def add(
        self,
        source: UUID,
        external_id: str,
        content: bytes | None = None,
        *,
        media_type: str | None = PLAIN,
        status: str = "fetched",
        kind: str = "added",
    ) -> tuple[UUID, UUID]:
        """Apply one change and return (asset id, revision id). ``content`` defaults to a
        document naming the item; a revision that is not fetched has none."""
        revision = uuid4().hex
        if status == "fetched":
            ref = await self.store.put(content or document(external_id), PLAIN)
            observed = RevisionInput(revision, content_hash=ref.content_hash, media_type=media_type)
        else:
            observed = RevisionInput(
                revision, crawl_status=status, media_type=media_type, reason="denied"
            )
        async with self.connect() as conn:
            done = await assets.apply_change(
                conn,
                Change(source, external_id, kind, revision, path=external_id, revision=observed),
            )
        assert done.asset_id is not None
        assert done.revision_id is not None
        return done.asset_id, done.revision_id

    async def delete(self, source: UUID, external_id: str) -> UUID:
        async with self.connect() as conn:
            done = await assets.apply_change(
                conn,
                Change(source, external_id, "deleted", uuid4().hex, path=external_id),
            )
        assert done.asset_id is not None
        return done.asset_id

    async def rows(self, sql: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.connect() as conn:
            cursor = await conn.execute(sql.encode(), params)
            return await cursor.fetchall()

    async def execute(self, sql: str, *params: object) -> None:
        async with self.connect() as conn:
            await conn.execute(sql.encode(), params)

    async def links(self) -> dict[UUID, tuple[str, str | None, str]]:
        """revision id -> (outcome, failure reason, selection)."""
        found = await self.rows(
            "SELECT l.revision_id, l.outcome, e.reason, l.selection FROM revision_extractions l "
            "LEFT JOIN extractions e ON e.id = l.extraction_id"
        )
        return {row[0]: (row[1], row[2], row[3]) for row in found}

    async def run(self, source: UUID, *adapters: Extractor, attempts: int = 1) -> None:
        handler = extract_job.build_handler(self.env, Extractors(tuple(adapters)))
        await handler(job(source, attempts=attempts))

    async def stalls(self) -> dict[UUID, tuple[str, str | None, int]]:
        """revision id -> (reason, extractor, attempts)."""
        found = await self.rows(
            "SELECT revision_id, reason, extractor, attempts FROM extraction_stalls"
        )
        return {row[0]: (row[1], row[2], row[3]) for row in found}


def job(source: UUID, payload: dict[str, Any] | None = None, *, attempts: int = 1) -> Job:
    """A leased ``extract`` job at its ``attempts``-th of 5 attempts."""
    now = datetime.now(UTC)
    body = {"source_id": str(source), "run_id": str(uuid4())} if payload is None else payload
    key = json.dumps(body)
    return Job(uuid4(), "extract", body, key, "running", attempts, 5, now, "w", now, None, now, now)
