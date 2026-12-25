"""The ``index`` pipeline job: a source's documents in OpenSearch follow the catalog (M08-3).

Level-triggered and idempotent (``brain.core.job_registry``): it takes every asset of the source
whose ledger entry differs from the catalog, never a run's change list. It removes what left the
index (a deletion, a revision that is not fetched, anything ``brain.permissions`` leaves out, such
as a retired collection), then writes what is pending, and ends with a count: documents that no
entry describes are swept away (``index_sweep.settle``; ``docs/work/M12-75.md``). One job per
source at a time holds an advisory lock, and every job holds the index lock shared, which a rebuild
takes exclusively (``index_locks``; ``docs/work/M08-9.md``). A result that is gone or damaged is
not taken for no text: the entry stays pending, and the two handlers of the worker also mark the
link, so that ``extract`` makes the result again (``docs/work/M12-92.md``). The permission terms
are those of ``brain.permissions``; this package decides nothing about access, and no index content
is shown before ``verify_hits`` (M08-2).
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Final
from uuid import UUID

from brain.core.embeddings import Embedder, EmbeddingSpace
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction import extract_job, extraction_store
from brain.permissions.evaluator import freshness_from_settings
from brain.permissions.index_terms_policy import TERMS_VERSION
from brain.search import index_ledger as ledger
from brain.search import index_locks as locks
from brain.search import index_mapping_policy as mapping
from brain.search.index_compare import compare
from brain.search.index_content import Content, asset_content
from brain.search.index_sweep import settle
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexRejected, IndexStale

logger = logging.getLogger(__name__)

JOB_KIND = "index"
JOB_AFTER = extract_job.JOB_KIND
PAGE: Final = 500
# Documents held in memory before they are written.
GROUP_CHUNKS: Final = 2_000


async def _ensure_index(
    env: Env, conn: ledger.Conn, client: OpenSearchClient, embedder: Embedder | None
) -> str:
    """The physical index to write to, a new generation if there is no alias yet; ``IndexStale``
    when the alias or the index's ``_meta`` is not what this configuration would have built."""
    space = None if embedder is None else embedder.space
    alias = env.settings.search_index
    targets = await client.alias_targets(alias)
    if not targets:
        async with locks.create_lock(conn):
            targets = await client.alias_targets(alias)
            if not targets:
                name = new_generation(env, space)
                body = mapping.index_body(space, env.settings.search_index_replicas)
                await client.create_index(name, body, exists_ok=False)
                try:
                    await client.put_alias(name, alias)
                except IndexRejected:  # refused, so nothing names it: none piles up per attempt
                    await client.delete_index(name)
                    raise
                logger.warning("search_index_created", extra={"fields": {"index": name}})
                targets = await client.alias_targets(alias)
    if not await is_usable(client, alias, targets, space):
        raise IndexStale
    return targets[0]


def new_generation(env: Env, space: EmbeddingSpace | None) -> str:
    """A name for a physical index created now."""
    alias = env.settings.search_index
    return mapping.generation_name(alias, space, env.clock(), secrets.token_hex(3))


async def is_usable(
    client: OpenSearchClient, alias: str, targets: list[str], space: EmbeddingSpace | None
) -> bool:
    """Whether ``targets``, the indexes of ``alias``, are one current index of ``space``."""
    space_key = None if space is None else space.key
    if len(targets) != 1 or not mapping.is_current_index(alias, space_key, targets[0]):
        return False
    return await client.meta(targets[0]) == mapping.index_meta(space)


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
        if content.lost is not None and writer.marks_lost:
            await extraction_store.mark_lost(writer.conn, pending.revision_id, content.lost)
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


def writer_for(
    env: Env,
    conn: ledger.Conn,
    client: OpenSearchClient,
    source_id: UUID,
    connector_type: str,
    index: str,
) -> Writer:
    """The writer of one source into ``index``, with the source's terms layout."""
    window = freshness_from_settings(env.settings).window(connector_type)
    layout = f"{TERMS_VERSION}:{int(window.total_seconds())}"
    return Writer(env, conn, client, source_id, index, layout)


async def write_source(writer: Writer, embedder: Embedder | None) -> None:
    """Make the writer's index follow the catalog for its source."""
    await _remove_departed(writer)
    await compare(writer)
    await _write_pending(writer, embedder)


async def index_source(
    env: Env,
    embedder: Embedder | None,
    client: OpenSearchClient,
    source_id: UUID,
    *,
    finish: Callable[[Writer], Awaitable[None]] = settle,
    mark_lost: bool = False,
) -> None:
    """The index job of one source. While a rebuild holds the index it does nothing: the
    rebuild's catch-up does this work. ``finish`` runs after the last write, under the same locks,
    also when there was nothing to write; it takes the documents that no entry describes.
    ``mark_lost`` needs the right to update the links, which a rebuild does not have."""
    async with env.connect() as conn:  # holds the locks; a second one is the store's, if it asks
        connector_type = await ledger.source_type(conn, source_id)
        if connector_type is None:
            return
        async with locks.shared_index_lock(conn) as granted:
            if not granted:
                logger.info("index_deferred", extra={"fields": {}})
                return
            async with locks.source_lock(conn, source_id):
                index = await _ensure_index(env, conn, client, embedder)
                writer = writer_for(env, conn, client, source_id, connector_type, index)
                writer = replace(writer, marks_lost=mark_lost)
                await write_source(writer, embedder)
                await finish(writer)


def build_handler(
    env: Env, embedder: Embedder | None, client: OpenSearchClient
) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``index`` jobs; without an embedder the index has no vectors."""

    async def handle(job: Job) -> None:
        source_id = trigger_payload(job).source_id
        await index_source(env, embedder, client, source_id, mark_lost=True)

    return handle
