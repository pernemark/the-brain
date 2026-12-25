"""The ``reindex`` job: one source's documents and code archives are written again (M12-4).

The operator asks for it (:func:`request`); the core enqueues it after nothing. The request marks
every ledger entry of the source as naming no index, so that the index job's own writer takes
every live item as a rewrite, and a job that is stopped goes on where it was. Then the documents
that no entry describes are swept away, and every repository with files is archived again. Nothing
is read from a source system, and nothing here decides who may see content.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from brain.core import jobs
from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.core.pipeline_trigger import RUN_ID, SOURCE_ID, trigger_payload
from brain.search import code_index_job, index_job, index_sweep
from brain.search import index_ledger as ledger
from brain.search import index_locks as locks
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import IndexBusy
from brain.search.zoekt_client import ZoektClient

logger = logging.getLogger(__name__)

JOB_KIND = "reindex"
JOB_AFTER = None


async def request(conn: ledger.Conn, source_id: UUID) -> UUID:
    """Mark the source's entries and enqueue its reindex in one transaction; the job's id.

    ``IndexBusy``, with nothing done, while a rebuild holds or waits for the index: marks set
    while it fills its index would make its count check fail."""
    run_id = uuid4()
    payload = {SOURCE_ID: str(source_id), RUN_ID: str(run_id)}
    async with locks.shared_index_lock(conn) as granted:
        if not granted:
            raise IndexBusy
        async with conn.transaction():
            await ledger.mark_stale(conn, source_id)
            return await jobs.enqueue(conn, JOB_KIND, payload, f"{JOB_KIND}:{run_id}")


async def _sweep(writer: Writer) -> None:
    await writer.client.refresh(writer.index)
    await index_sweep.sweep(writer)


async def reindex_source(
    env: Env,
    embedder: Embedder | None,
    client: OpenSearchClient,
    zoekt: ZoektClient,
    source_id: UUID,
) -> None:
    """Write the source's documents and archives again. A source that is gone or disabled, or an
    index a rebuild holds, leaves its part undone."""
    fields = {"source_id": str(source_id)}
    logger.info("reindex_started", extra={"fields": fields})
    await index_job.index_source(env, embedder, client, source_id, finish=_sweep, mark_lost=True)
    await code_index_job.index_code(env, zoekt, source_id, force=True)
    logger.info("reindex_finished", extra={"fields": fields})


def build_handler(
    env: Env, embedder: Embedder | None, client: OpenSearchClient, zoekt: ZoektClient
) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``reindex`` jobs."""

    async def handle(job: Job) -> None:
        source_id = trigger_payload(job).source_id
        await reindex_source(env, embedder, client, zoekt, source_id)

    return handle
