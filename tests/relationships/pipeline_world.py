"""The world of the end-to-end ``related`` suite (M09-12 decisions 2 to 4): four sources of three
connector types, the real worker with the registered handlers (all but the index job), real
PostgreSQL and the embeddings stand-in. Everything reaches the database through the queue."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.core import connector_api, engine, jobs
from brain.core.catalog import sources
from brain.core.connector_protocol import ConnectorFactory
from brain.core.connector_registry import Registry
from brain.core.engine_env import Env
from brain.core.principals import Subject, parse_principal
from brain.relationships import traversal
from brain.relationships.related_types import Related, RelatedEdge
from brain.search import index_job
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.fake_content_store import FakeContentStore
from brain.worker import registry as worker_registry
from tests.relationships.pipeline_corpus import CORPUS, Item
from tests.relationships.support import FRESHNESS, scope_for

# The fixed order of a round; the tracker is synced last.
ORDER = ("orders", "platform", "docs", "tracker")
TYPES = {"orders": "github", "platform": "github", "docs": "web", "tracker": "jira"}
TABLES = (
    "relationships",
    "relationship_evidence",
    "relationship_links",
    "relationship_inferences",
    "relationship_vectors",
)
MAX_ROUNDS = 6
WAIT = 60.0
DIMENSION = 256


def group(connector_type: str) -> str:
    return f"{connector_type}:group/all"


def reader(*connector_types: str) -> Subject:
    """A user holding the group of each given connector type."""
    held = connector_types or ("github", "web", "jira")
    return Subject("user", "reader", [parse_principal(group(t)) for t in held])


class TypedConnector:
    """One connector type over a :class:`FakeConnector` per source, giving each fetched item its
    media type, title and canonical link."""

    def __init__(self, connector_type: str) -> None:
        self.connector_type = connector_type
        self.principal_namespaces = frozenset({connector_type})
        self.fakes: dict[UUID, FakeConnector] = {}
        self.items: dict[UUID, dict[str, Item]] = {}

    async def discover(self, source: connector_api.Source) -> Any:
        return await self.fakes[source.id].discover(source)

    async def changes(self, source: connector_api.Source, checkpoint: Any) -> Any:
        return await self.fakes[source.id].changes(source, checkpoint)

    async def permissions(self, source: connector_api.Source, item_ref: Any) -> Any:
        return await self.fakes[source.id].permissions(source, item_ref)

    async def fetch(self, source: connector_api.Source, item_ref: Any) -> Any:
        found = await self.fakes[source.id].fetch(source, item_ref)
        item = self.items[source.id][item_ref.external_id]
        return dataclasses.replace(
            found,
            media_type=item.media_type,
            title=item.path.rsplit("/", 1)[-1],
            canonical_url=item.url,
        )


def _factory(connector: TypedConnector) -> ConnectorFactory:
    return lambda: connector


class PipelineWorld:
    def __init__(self, url: str, env: Env) -> None:
        self.url, self.env = url, env
        self.connectors = {t: TypedConnector(t) for t in ("github", "web", "jira")}
        self.sources: dict[str, UUID] = {}
        self.backends: dict[str, FakeBackend] = {}
        self.ids: dict[UUID, str] = {}
        self._jobs = 0
        self.worker: asyncio.Task[None] | None = None

    async def add_source(self, name: str) -> None:
        connector_type = TYPES[name]
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            made = await sources.upsert(conn, name=name, connector_type=connector_type)
        backend = FakeBackend()
        connector = self.connectors[connector_type]
        connector.fakes[made.id] = FakeConnector(
            backend,
            connector_type=connector_type,
            principal_namespaces=frozenset({connector_type}),
        )
        connector.items[made.id] = {}
        self.sources[name], self.backends[name] = made.id, backend

    def put(self, name: str, item: Item) -> None:
        """Add the item at the source, or change its content."""
        backend = self.backends[name]
        self.connectors[TYPES[name]].items[self.sources[name]][item.path] = item
        known = backend.items.get(item.path)
        if known is not None and not known.deleted:
            backend.change(item.path, item.content.encode())
            return
        if item.collection is not None:
            backend.collection(item.collection, item.collection)
        backend.add(
            item.path,
            item.path,
            item.content.encode(),
            principals=(group(TYPES[name]),),
            collection=item.collection,
        )

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(query.encode(), params)
            return await cursor.fetchall()

    async def _idle(self) -> None:
        """Wait until no job is queued or running, then require that every job succeeded."""
        assert self.worker is not None
        async with asyncio.timeout(WAIT):
            while await self.rows("SELECT 1 FROM jobs WHERE state IN ('queued', 'running')"):
                assert not self.worker.done(), "the worker stopped"
                await asyncio.sleep(0.01)
        failed = await self.rows(
            "SELECT kind, state, last_error FROM jobs WHERE state <> 'succeeded'"
        )
        assert not failed, failed

    async def run(self, kind: str, name: str) -> None:
        """One ``sync`` or ``reconcile`` job of the source, and everything that follows it."""
        self._jobs += 1
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            await jobs.enqueue(
                conn,
                kind,
                {"source_id": str(self.sources[name])},
                f"{kind}:{name}:{self._jobs}",
                max_attempts=1,
            )
        await self._idle()

    async def _state(self) -> list[list[tuple[Any, ...]]]:
        return [await self.rows(f"SELECT * FROM {table} ORDER BY 1, 2") for table in TABLES]

    async def settle(self) -> None:
        """Rounds of one sync per source until a round changes no relationship row."""
        before = await self._state()
        for _ in range(MAX_ROUNDS):
            for name in ORDER:
                await self.run("sync", name)
            after = await self._state()
            if after == before:
                return
            before = after
        pytest.fail(f"the world did not settle in {MAX_ROUNDS} rounds")

    async def asset(self, path: str) -> UUID:
        ((found,),) = await self.rows("SELECT id FROM assets WHERE external_id = %s", path)
        return UUID(str(found))

    async def related(
        self, path: str, *, subject: Subject | None = None, depth: int = 1
    ) -> Related:
        who = subject or reader()
        root = await self.asset(path)
        for asset_id, found in await self.rows("SELECT id, external_id FROM assets"):
            self.ids[UUID(str(asset_id))] = found
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            return await traversal.related(
                conn,
                who,
                scope_for(who, *self.sources.values()),
                root,
                predicates=None,
                depth=depth,
                limit=1000,
                freshness=FRESHNESS,
            )

    def name(self, asset_id: UUID | None) -> str | None:
        return None if asset_id is None else self.ids[asset_id]

    def described(self, edge: RelatedEdge) -> tuple[int, str, str, str, str | None]:
        """(hop, subject, predicate, key, object), assets by their external id."""
        subject = self.ids[edge.subject_asset_id]
        return (
            edge.hop,
            subject,
            edge.predicate,
            edge.object_key,
            self.name(edge.object_asset_id),
        )

    def edge(self, result: Related, subject: str, key: str) -> RelatedEdge:
        """The one shown edge of ``subject`` under ``key``."""
        (found,) = [
            edge
            for edge in result.edges
            if self.ids[edge.subject_asset_id] == subject and edge.object_key == key
        ]
        return found


@contextlib.asynccontextmanager
async def pipeline_world(url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PipelineWorld]:
    """The corpus at its sources, with a running worker; not yet synced."""
    pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]] = AsyncConnectionPool(
        url, min_size=1, max_size=8, timeout=10, open=False
    )
    async with contextlib.AsyncExitStack() as resources:
        await pool.open(wait=True)
        resources.push_async_callback(pool.close)
        stand_in = resources.enter_context(EmbeddingsStandIn(DIMENSION))
        settings = Settings.model_validate(
            {
                "database_pool_max": 8,
                "embeddings_endpoint": stand_in.url,
                "embeddings_model": "stand-in",
                "embeddings_model_version": "1",
                "embeddings_dimension": DIMENSION,
            }
        )
        env = Env(
            settings,
            pool.connection,
            FakeContentStore(pool.connection),
            lambda: datetime.now(UTC),
        )
        world = PipelineWorld(url, env)
        types = Registry()
        for connector_type, connector in world.connectors.items():
            types.register(connector_type, _factory(connector))
        monkeypatch.setattr(connector_api, "get", types.get)
        for name in ORDER:
            await world.add_source(name)
            for item in CORPUS[name]:
                world.put(name, item)
        handlers = await worker_registry.job_handlers(env, resources)
        extra = tuple(h for h in handlers if h.kind != index_job.JOB_KIND)
        stop = asyncio.Event()
        world.worker = asyncio.create_task(
            engine.run_worker(env, stop, extra=extra, poll_seconds=0.01)
        )
        try:
            yield world
        finally:
            stop.set()
            await asyncio.wait_for(world.worker, WAIT)
