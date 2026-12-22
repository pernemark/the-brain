"""The ``index`` pipeline job: a source's documents in OpenSearch follow the catalog (M08-3).

Level-triggered and idempotent (``brain.core.job_registry``): it takes every asset of the source
whose ledger entry differs from the catalog, never a run's change list. It removes what left the
index (a deletion, a revision that is not fetched, anything ``brain.permissions`` leaves out, such
as a retired collection), then writes what is pending. One job per source at a time holds an
advisory lock. The permission terms are those of ``brain.permissions``; this package decides
nothing about access, and no index content is shown before ``verify_hits`` (M08-2).
"""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Final
from uuid import UUID

import psycopg

from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction import extract_job
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.index_terms_policy import TERMS_VERSION
from brain.search import index_ledger as ledger
from brain.search import index_mapping_policy as mapping
from brain.search.index_content import Content, asset_content
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy, IndexStale

JOB_KIND = "index"
JOB_AFTER = extract_job.JOB_KIND
PAGE: Final = 500
# Documents held in memory before they are written.
GROUP_CHUNKS: Final = 2_000
LOCK_TIMEOUT_SECONDS: Final = 30.0
_LOCK_DOMAIN: Final = b"brain-search-index\x00"


def lock_key(source_id: UUID) -> int:
    """The advisory lock of a source's index job: 64 signed bits."""
    digest = hashlib.sha256(_LOCK_DOMAIN + source_id.bytes).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextlib.asynccontextmanager
async def _source_lock(conn: ledger.Conn, source_id: UUID) -> AsyncIterator[None]:
    key = lock_key(source_id)
    busy = False
    try:
        try:
            async with conn.transaction():
                await conn.execute(
                    "SELECT set_config('lock_timeout', %s, true)",
                    (f"{round(LOCK_TIMEOUT_SECONDS * 1000)}ms",),
                )
                await conn.execute("SELECT pg_advisory_lock(%s)", (key,))
        except psycopg.errors.LockNotAvailable:
            busy = True
        if busy:
            raise IndexBusy
        yield
    finally:
        if not busy:
            try:
                async with conn.transaction():
                    await conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
            except psycopg.Error:
                await conn.close()  # the lock goes with the session, never back to the pool


async def _ensure_index(env: Env, client: OpenSearchClient, embedder: Embedder | None) -> str:
    """The physical index to write to, created if there is no alias yet; ``IndexStale`` when the
    alias or the index's ``_meta`` is not what this configuration would have built."""
    space = None if embedder is None else embedder.space
    alias = env.settings.search_index
    name = mapping.index_name(alias, space)
    targets = await client.alias_targets(alias)
    if not targets:
        body = mapping.index_body(space, env.settings.search_index_replicas)
        await client.create_index(name, body)
        await client.put_alias(name, alias)
        targets = await client.alias_targets(alias)
    if targets != [name] or await client.meta(name) != mapping.index_meta(space):
        raise IndexStale
    return name


async def _remove_departed(writer: Writer) -> None:
    """Documents of deleted and unfetched assets, then of whatever the terms leave out."""
    after: UUID | None = None
    while page := await ledger.leaving_page(writer.conn, writer.source_id, after, PAGE):
        await writer.remove(page)
        after = page[-1].asset_id
    after = None
    while page := await ledger.entry_page(writer.conn, writer.source_id, after, PAGE):
        kept = await writer.terms([entry.asset_id for entry in page])
        await writer.remove([entry for entry in page if entry.asset_id not in kept])
        after = page[-1].asset_id


async def _rewrite(writer: Writer, embedder: Embedder | None, page: list[ledger.Pending]) -> None:
    """Load, embed and write ``page``. Nothing is read for an asset the terms leave out."""
    if not page:
        return
    live = await writer.terms([pending.asset_id for pending in page])
    await writer.remove(
        [
            ledger.Indexed(pending.asset_id, pending.chunks)
            for pending in page
            if pending.asset_id not in live and pending.chunks
        ]
    )
    space = None if embedder is None else embedder.space
    group: list[tuple[ledger.Pending, Content]] = []
    held = 0
    for pending in page:
        if pending.asset_id not in live:
            continue
        content = await asset_content(writer.env, writer.conn, embedder, space, pending)
        group.append((pending, content))
        held += len(content.documents)
        if held >= GROUP_CHUNKS:
            await writer.write(group)
            group, held = [], 0
    await writer.write(group)


async def _write_pending(writer: Writer, embedder: Embedder | None) -> None:
    after: UUID | None = None
    while page := await ledger.pending_page(
        writer.conn,
        writer.source_id,
        after,
        index=writer.index,
        layout=writer.layout,
        limit=PAGE,
    ):
        gaps = await writer.refresh([pending for pending in page if not pending.rewrite])
        await _rewrite(writer, embedder, [p for p in page if p.rewrite] + gaps)
        after = page[-1].asset_id


async def _index_source(
    env: Env, embedder: Embedder | None, client: OpenSearchClient, source_id: UUID
) -> None:
    async with env.connect() as conn:  # holds the lock; a second one is the store's, if it asks
        connector_type = await ledger.source_type(conn, source_id)
        if connector_type is None:
            return
        async with _source_lock(conn, source_id):
            index = await _ensure_index(env, client, embedder)
            window = freshness_from_settings(env.settings).window(connector_type)
            layout = f"{TERMS_VERSION}:{int(window.total_seconds())}"
            writer = Writer(env, conn, client, source_id, index, layout)
            await _remove_departed(writer)
            await _write_pending(writer, embedder)


def build_handler(
    env: Env, embedder: Embedder | None, client: OpenSearchClient
) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``index`` jobs; without an embedder the index has no vectors."""

    async def handle(job: Job) -> None:
        await _index_source(env, embedder, client, trigger_payload(job).source_id)

    return handle
