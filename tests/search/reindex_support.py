"""Ask for a reindex of a world's source and run the queued job (M12-4). Synthetic data only."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

import httpx

from brain.core import jobs
from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.search import reindex_job
from brain.search.opensearch_client import OpenSearchClient
from brain.search.zoekt_client import ZoektClient
from brain.testing.fake_embedder import FakeEmbedder
from tests.search.support import World


class Texts(FakeEmbedder):
    """A fake embedder that keeps every text it was given."""

    def __init__(self, dimension: int = 64) -> None:
        super().__init__(dimension)
        self.texts: list[str] = []

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        self.texts += texts
        return await super().embed_batch(texts, purpose)


async def request(world: World, source: UUID) -> UUID:
    async with world.connect() as conn:
        await conn.set_autocommit(True)
        return await reindex_job.request(conn, source)


async def run(
    world: World,
    job_id: UUID,
    embedder: Embedder | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    zoekt: httpx.AsyncBaseTransport | None = None,
    env: Env | None = None,
) -> None:
    """The handler on the queued job."""
    async with world.connect() as conn:
        job = await jobs.get(conn, job_id)
    assert job is not None
    env = env or world.env
    search = OpenSearchClient(env.settings, transport)
    code = ZoektClient(env.settings, zoekt)
    try:
        await reindex_job.build_handler(env, embedder, search, code)(job)
    finally:
        await search.aclose()
        await code.aclose()


async def reindex(
    world: World,
    source: UUID,
    embedder: Embedder | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    await run(world, await request(world, source), embedder, transport)


async def marked(world: World, source: UUID) -> int:
    rows = await world.rows(
        "SELECT count(*) FROM search_index_entries WHERE source_id = %s AND index_name = ''",
        source,
    )
    return int(rows[0][0])


async def queued(world: World) -> Sequence[tuple[Any, ...]]:
    return await world.rows("SELECT id, state FROM jobs WHERE kind = 'reindex' ORDER BY created_at")
