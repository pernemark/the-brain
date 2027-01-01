"""The document index's part of the purge (``docs/work/M12-6.md`` decisions 4 and 6).

:func:`purge_replaced` deletes the indexes that a killed rebuild left behind: no ledger entry
leads to the text in them. :func:`source_documents` holds the locks of one source's documents while
the caller purges its items, so no index job writes one in between; :func:`remove` takes a batch
out as the index job does. The sweep of documents that no entry describes comes first: once the
entries of a batch are gone, nothing would lead a later run back to a crash's leftover.

Nothing here reads permission facts, and only deletions are sent to the index.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Sequence
from uuid import UUID

from brain.config import Settings
from brain.core.embeddings import EmbeddingSpace
from brain.core.engine_env import Env
from brain.search import index_job, index_rebuild, index_sweep
from brain.search import index_ledger as ledger
from brain.search import index_locks as locks
from brain.search import index_mapping_policy as mapping
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy, IndexStale


async def purge_replaced(env: Env, conn: ledger.Conn, client: OpenSearchClient) -> int:
    """Delete every owned index that the alias does not name; how many.

    ``RebuildBusy`` while a rebuild or a check runs. The create lock is held too: an index job that
    makes the first index holds it until the alias names that index. Without an alias nothing is
    deleted, and an owned index is ``IndexStale``: the alias may have been lost by mistake."""
    alias = env.settings.search_index
    async with locks.rebuild_lock(conn), locks.create_lock(conn):
        live = await client.alias_targets(alias)
        if live:
            return await index_rebuild.delete_unnamed(client, conn, alias, live)
        if any(mapping.is_owned_index(alias, n) for n in await client.alias_indexes(alias)):
            raise IndexStale
        return 0


_NAMES = "SELECT EXISTS (SELECT 1 FROM search_index_entries WHERE revision_id = ANY(%s))"


def _space(settings: Settings) -> EmbeddingSpace | None:
    """The space the index was built for, from the settings alone: nothing is embedded here."""
    if settings.embeddings_endpoint is None:
        return None
    return EmbeddingSpace(
        settings.embeddings_model or "",
        settings.embeddings_model_version or "",
        settings.embeddings_dimension or 0,
        settings.embeddings_query_prefix,
        settings.embeddings_document_prefix,
    )


@contextlib.asynccontextmanager
async def source_documents(
    env: Env, conn: ledger.Conn, client: OpenSearchClient, source_id: UUID, connector_type: str
) -> AsyncIterator[Writer | None]:
    """The writer of the source, swept, under the shared index lock and the source's lock; ``None``
    without an index, when the source has no entry either.

    ``IndexBusy`` while a rebuild holds the index or a job the source; ``IndexStale`` when the
    alias does not name one current index. An enabled source, a disabled and a removed one alike."""
    async with locks.shared_index_lock(conn) as granted:
        if not granted:
            raise IndexBusy
        async with locks.source_lock(conn, source_id):
            alias = env.settings.search_index
            targets = await client.alias_targets(alias)
            if not targets and not await ledger.entry_page(conn, source_id, None, 1):
                yield None
                return
            if not await index_job.is_usable(client, alias, targets, _space(env.settings)):
                raise IndexStale
            writer = index_job.writer_for(env, conn, client, source_id, connector_type, targets[0])
            await client.refresh(writer.index)
            await index_sweep.sweep(writer)
            yield writer


async def names_revision(conn: ledger.Conn, revision_ids: Sequence[UUID]) -> bool:
    """Whether a document was made from one of these revisions: the index has not taken a newer
    one yet (M12-111)."""
    row = await (await conn.execute(_NAMES, (list(revision_ids),))).fetchone()
    return row is not None and row[0] is True


async def remove(writer: Writer, asset_ids: Sequence[UUID]) -> None:
    """Delete the documents of these assets of the writer's source and then their entries."""
    held = await ledger.chunk_counts(writer.conn, writer.source_id, list(asset_ids))
    await writer.remove([ledger.Indexed(asset, chunks) for asset, chunks in held.items()])
