"""One database, one bucket, one index and six sources of five connector types
(``docs/work/M08-8.md`` decision 1): every source is synced through its real connector class, and
the worker's own handlers extract and index what it gave. Nothing is written to an index here.

``build`` gives the world; ``run`` syncs one source and does every job that follows; ``ask``
searches as a subject. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from psycopg_pool import AsyncConnectionPool

from brain.config import Settings
from brain.core import engine, jobs, service_identities
from brain.core.engine_env import Env
from brain.core.http_embedder import HttpEmbedder
from brain.core.principals import Subject, parse_principal
from brain.core.s3_content_store import S3ContentStore
from brain.extraction.anchor_calc import parse_anchor
from brain.extraction.anchors import LineAnchor, PageAnchor
from brain.extraction.document import Document
from brain.extraction.document_codec import decode
from brain.extraction.excerpt_calc import stands_at
from brain.permissions import evaluator
from brain.permissions.scope_policy import EffectiveScope, intersect
from brain.search import document_search
from brain.search.combined_results import SearchHit, SearchResults
from brain.search.combined_search import search
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing import services
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.postgres import temporary_database
from brain.worker import registry as worker_registry
from tests.connectors.web.sync_support import bucket
from tests.core.content_store_support import provider
from tests.extraction import child_adapter
from tests.search import query_support as q
from tests.search.code_support import SPOOL_DIR, CodeWorld
from tests.search.sources import feeds
from tests.search.sources.corpus import ITEMS
from tests.worker.support import store_secrets

DIMENSION: Final = 256
WAIT: Final = 180.0
SERVICES: Final = ("reader-one", "reader-two")
Row = tuple[Any, ...]


class World:
    def __init__(self, url: str, settings: dict[str, Any]) -> None:
        self.url = url
        self.values = settings
        self.alias: str = settings["search_index"]
        self.feeds: dict[str, feeds.Feed] = {}
        self.pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]] = AsyncConnectionPool(
            url, min_size=1, max_size=8, timeout=10, open=False
        )
        self.code: CodeWorld
        self._jobs = 0

    def settings(self, feed: feeds.Feed | None = None) -> Settings:
        own = {} if feed is None else feed.settings
        office = {"office_extractor_endpoint": child_adapter.ENDPOINT}
        return Settings.model_validate(own | office | self.values)

    def store(self, settings: Settings) -> S3ContentStore:
        return S3ContentStore(settings, provider(self.url))

    async def rows(self, query: str, *params: object) -> list[Row]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(query.encode(), params)
            return [tuple(row) for row in await cursor.fetchall()]

    # --- the pipeline ---------------------------------------------------------------------------

    async def run(self, name: str, *kinds: str) -> None:
        """A ``sync`` job of the source (or the given kinds), and everything that follows."""
        feed = self.feeds[name]
        settings = self.settings(feed)
        secrets = Path(settings.secrets_dir)
        secrets.mkdir(parents=True, exist_ok=True)
        store_secrets(
            secrets,
            services.require(services.S3_ACCESS_KEY),
            services.require(services.S3_SECRET_KEY),
        )
        # The platform's clock, as in production: web, file and Git reads are stamped with it.
        env = Env(settings, self.pool.connection, self.store(settings), lambda: datetime.now(UTC))
        with feed.seams():
            async with contextlib.AsyncExitStack() as held:
                with child_adapter.child_in_place_of_the_service():
                    handlers = await worker_registry.job_handlers(env, held)
                stop = asyncio.Event()
                worker = asyncio.create_task(
                    engine.run_worker(
                        env,
                        stop,
                        extra=handlers,
                        poll_seconds=0.01,
                    )
                )
                try:
                    for kind in kinds or ("sync",):
                        await self._enqueue(kind, feed)
                        await self._idle(worker)
                finally:
                    stop.set()
                    await asyncio.wait_for(worker, WAIT)
        if name == "forge":
            await self._served(feed.source_id)
        await self._refresh()

    async def chunks(self) -> tuple[int, int]:
        """How many chunks the index holds, and how many of them hold no vector."""
        without = {"query": {"bool": {"must_not": {"exists": {"field": "vector"}}}}}
        async with httpx.AsyncClient(base_url=self.values["search_url"], trust_env=False) as client:
            counts = []
            for body in (None, without):
                answer = await client.post(f"/{self.alias}/_count", json=body)
                answer.raise_for_status()
                counts.append(int(answer.json()["count"]))
        return counts[0], counts[1]

    async def _refresh(self) -> None:
        """Make every write to the index visible to searches."""
        async with httpx.AsyncClient(base_url=self.values["search_url"], trust_env=False) as client:
            (await client.post(f"/{self.alias}*/_refresh")).raise_for_status()

    async def _enqueue(self, kind: str, feed: feeds.Feed) -> None:
        self._jobs += 1
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            await jobs.enqueue(
                conn,
                kind,
                {"source_id": str(feed.source_id)},
                f"{kind}:{feed.name}:{self._jobs}",
                max_attempts=1,
            )

    async def _idle(self, worker: asyncio.Task[None]) -> None:
        async with asyncio.timeout(WAIT):
            while await self.rows("SELECT 1 FROM jobs WHERE state IN ('queued', 'running')"):
                assert not worker.done(), "the worker stopped"
                await asyncio.sleep(0.02)
        failed = await self.rows(
            "SELECT kind, state, last_error FROM jobs WHERE state <> 'succeeded'"
        )
        assert not failed, failed

    async def _served(self, source: UUID) -> None:
        """Wait until Zoekt serves what the source's manifests say."""
        rows = await self.rows(
            "SELECT DISTINCT ON (repo_key) repo_key, snapshot FROM code_index_snapshots "
            "WHERE source_id = %s ORDER BY repo_key, created_at DESC",
            source,
        )
        await self.code.until(source, {str(row[0]): str(row[1]) for row in rows})

    # --- the askers -----------------------------------------------------------------------------

    def user(self, second: bool = False) -> Subject:
        held = feeds.SECOND_USER if second else feeds.FIRST_USER
        name = "second" if second else "first"
        return Subject("user", name, [parse_principal(value) for value in held])

    async def identities(self) -> None:
        """Two service identities with the same principals; only the second's sources hold the
        second web source (amendment 2026-12-24)."""
        ids = {name: feed.source_id for name, feed in self.feeds.items()}
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            for number, name in enumerate(SERVICES):
                await service_identities.add(conn, name)
                await service_identities.set_principals(conn, name, list(feeds.FIRST_USER))
                held = [i for key, i in ids.items() if number or key != "intranet"]
                await service_identities.set_sources(conn, name, held)

    async def service(
        self, name: str, asked: frozenset[UUID] | None = None
    ) -> tuple[Subject, EffectiveScope]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            identity = await service_identities.load(conn, name)
            entitled = await evaluator.service_entitlement(conn, identity)
        return identity.subject(), intersect(asked, entitled)

    async def scope(self, subject: Subject) -> EffectiveScope:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            return intersect(None, await evaluator.user_entitlement(conn, subject))

    async def ask(
        self,
        text: str,
        subject: Subject | None = None,
        *,
        scope: EffectiveScope | None = None,
        vectors: bool = False,
    ) -> SearchResults:
        who = subject or self.user()
        within = scope or await self.scope(who)
        settings = self.settings()
        documents = OpenSearchClient(settings)
        code = ZoektClient(settings)
        embedder = HttpEmbedder(settings) if vectors else None
        # The search is keyword only, and says nothing, when it has no vector for the text: a run
        # with vectors records what each query was given.
        used: list[object] = []
        real = document_search._query_vector

        async def spy(*args: Any) -> Any:
            used.append(await real(*args))
            return used[-1]

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(document_search, "_query_vector", spy)
            try:
                async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
                    found = await search(
                        conn,
                        who,
                        within,
                        text,
                        limit=10,
                        freshness=q.DAY,
                        documents=documents,
                        alias=self.alias,
                        embedder=embedder,
                        code=code,
                    )
                if vectors:
                    assert used, f"searched without a vector: {text}"
                    assert None not in used, f"searched without a vector: {text}"
                return found
            finally:
                await documents.aclose()
                await code.aclose()
                if embedder is not None:
                    await embedder.aclose()

    # --- what a hit says ------------------------------------------------------------------------

    async def keys(self) -> dict[UUID, str]:
        """The asset id of every corpus item the catalog holds, live or not."""
        found: dict[UUID, str] = {}
        for name, feed in self.feeds.items():
            column = "path" if name == "share" else "external_id"
            rows = await self.rows(
                f"SELECT id, {column} FROM assets WHERE source_id = %s", feed.source_id
            )
            by_ref = {str(ref): asset for asset, ref in rows}
            for item in ITEMS.values():
                if item.source == name and feed.ref(item.key) in by_ref:
                    found[by_ref[feed.ref(item.key)]] = item.key
        return found

    async def content(self, asset: UUID) -> tuple[bytes, str]:
        """The stored bytes of the asset's current revision and its revision."""
        ((digest, revision),) = await self.rows(
            "SELECT r.content_hash, r.source_revision FROM assets a "
            "JOIN asset_revisions r ON r.id = a.current_revision_id WHERE a.id = %s",
            asset,
        )
        return await self.store(self._reader()).get(digest), str(revision)

    async def document(self, asset: UUID) -> Document:
        ((digest,),) = await self.rows(
            "SELECT e.result_hash FROM assets a "
            "JOIN revision_extractions l ON l.revision_id = a.current_revision_id "
            "JOIN extractions e ON e.id = l.extraction_id WHERE a.id = %s",
            asset,
        )
        result = decode(await self.store(self._reader()).get(digest))
        assert isinstance(result.outcome, Document), result.outcome
        return result.outcome

    def _reader(self) -> Settings:
        return self.settings(next(iter(self.feeds.values())))

    async def stands(self, hit: SearchHit, key: str, anchor: str) -> bool:
        """Whether a piece of the hit shows the place ``anchor`` and stands at the anchor it
        cites: a range of lines or pages must hold the place, any other anchor must be it. A code
        file's lines are read in the stored source bytes, a document's with ``stands_at``."""
        wanted = parse_anchor(anchor)
        for piece in hit.pieces:
            found = piece.anchor
            if isinstance(found, LineAnchor | PageAnchor) and isinstance(wanted, type(found)):
                if not found.first <= wanted.first <= found.last:
                    continue
            elif found != wanted:
                continue
            assert found is not None
            if is_code(key):
                assert isinstance(found, LineAnchor)
                data, _ = await self.content(hit.facts.asset.id)
                lines = "\n".join(data.decode().split("\n")[found.first - 1 : found.last])
                shown = [line for line in piece.text.split("\n") if line.strip()]
                if shown and all(line in lines for line in shown):
                    return True
            elif stands_at(await self.document(hit.facts.asset.id), found, piece.text):
                return True
        return False


def is_code(key: str) -> bool:
    return ITEMS[key].name.endswith(".py")


async def _drop_indexes(url: str, alias: str) -> None:
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=60) as client:
        answer = await client.get(f"/_cat/indices/{alias}*?format=json")
        for row in answer.json() if answer.status_code == 200 else []:
            await client.delete(f"/{row['index']}")


@contextlib.asynccontextmanager
async def build(absent: frozenset[str] = frozenset()) -> AsyncIterator[World]:
    """The world with every corpus item at its source except ``absent``, synced and indexed."""
    spool = Path(services.require(SPOOL_DIR))
    with (
        temporary_database(services.database_url()) as url,
        tempfile.TemporaryDirectory(prefix="quillmoor-") as made,
        bucket() as (endpoint, bucket_name),
        EmbeddingsStandIn(DIMENSION) as stand_in,
    ):
        root = Path(made)
        world = World(
            url,
            {
                "database_pool_max": 8,
                "worker_concurrency": 2,
                "content_store_endpoint": endpoint,
                "content_store_bucket": bucket_name,
                "search_url": services.require(services.OPENSEARCH_URL).rstrip("/"),
                "search_index": f"t-{uuid4().hex[:16]}",
                "search_index_replicas": 0,
                "zoekt_url": services.require(services.ZOEKT_URL).rstrip("/"),
                "zoekt_spool_dir": str(spool),
                "tika_endpoint": services.require(services.TIKA_URL).rstrip("/"),
                "embeddings_endpoint": stand_in.url,
                "embeddings_model": "stand-in",
                "embeddings_model_version": "1",
                "embeddings_dimension": DIMENSION,
            },
        )
        code_root = root / "code"
        code_root.mkdir()
        world.code = CodeWorld(url, code_root, spool)
        await world.pool.open(wait=True)
        try:
            async with contextlib.AsyncExitStack() as held:
                for made_feed in (
                    feeds.web_feed(url, "site"),
                    feeds.web_feed(url, "intranet"),
                    feeds.wiki_feed(url, root / "wiki", absent),
                    feeds.tracker_feed(url, root / "tracker", absent),
                    feeds.forge_feed(url, root / "forge", absent),
                    feeds.share_feed(url, absent),
                ):
                    feed = await held.enter_async_context(made_feed)
                    world.feeds[feed.name] = feed
                    if "secrets_dir" not in feed.settings:
                        secrets = root / f"secrets-{feed.name}"
                        feed.settings = feed.settings | {"secrets_dir": secrets}
                    world.code.sources.append(feed.source_id)
                for name in world.feeds:
                    await world.run(name)
                await world.identities()
                yield world
        finally:
            await world.pool.close()
            with contextlib.suppress(Exception):
                await world.code.remove_shards()
            await _drop_indexes(world.values["search_url"], world.alias)
