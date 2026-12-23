"""The ``infer_relationships`` pipeline job: candidate relationships with evidence (M09-9, D10).

Level-triggered and idempotent. A subject is the current fetched revision of a live asset of the
job's source that the link job has recorded (the job runs after it, M09-13) and that has no
inference row matching the embedding space, ``METHOD_VERSION``, its extraction record and its
explicit targets. An asset keeps one inference row, written in one transaction with the evidence,
under the asset's lock. Vectors for all pending subjects are made first, so
that subjects of one run can find each other; then each subject is scored and written by one
``store.record``. A run compares at most ``MAX_COMPARISONS`` vectors, checked between subjects
only, and always finishes one; the rest stay pending.

Errors of the embedder and the database fail the job, which is retried. The job enqueues nothing.
Nothing it writes is shown without the permission decision of ``traversal.related``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from uuid import UUID

from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction.records import RevisionExtraction, extraction_for
from brain.relationships import co_reference, embedding_inference, link_job, store, store_rows
from brain.relationships import inference_store as queries
from brain.relationships.claims import RevisionRef

JOB_KIND = "infer_relationships"
JOB_AFTER = link_job.JOB_KIND
METHOD_VERSION = 2
MAX_COMPARISONS = 5_000_000
PAGE = 500
METHODS = frozenset({"co_reference", "embedding"})


async def _pending(
    conn: queries.AConn, source_id: UUID, space_key: str | None
) -> AsyncIterator[queries.Subject]:
    after: UUID | None = None
    while page := await queries.pending_page(
        conn, source_id, after, space_key=space_key, method_version=METHOD_VERSION, limit=PAGE
    ):
        for subject in page:
            yield subject
        after = page[-1].revision_id


async def _record_of(conn: queries.AConn, subject: queries.Subject) -> RevisionExtraction | None:
    async with conn.transaction():
        return await extraction_for(conn, subject.revision_id)


async def _infer(
    env: Env, conn: queries.AConn, embedder: Embedder | None, subject: queries.Subject
) -> int:
    """Score and write one subject; the number of vectors compared."""
    record = await _record_of(conn, subject)
    vector = None
    if embedder is not None:
        vector = await embedding_inference.ensure_vector(conn, env.store, embedder, subject, record)
    targets, digest = await queries.targets_with_digest(conn, subject.revision_id)
    claims = await co_reference.candidates(conn, subject, targets)
    compared = 0
    if embedder is not None and record is not None and vector is not None:
        space_key = embedder.space.key
        found, compared = await embedding_inference.nearest(
            conn, space_key, subject.asset_id, vector
        )
        claims += await embedding_inference.claims_for(
            env.store, record, subject.asset_id, space_key, found
        )
    ref = RevisionRef(subject.asset_id, subject.revision_id)
    # Together: the evidence and the inference row must never disagree. The link record is checked
    # again under the asset's lock: without it, ``record`` would drop reviewed candidates.
    async with conn.transaction():
        await store_rows.lock_asset(conn, subject.asset_id)
        if not await queries.linked(conn, subject.revision_id):
            return compared
        done = await store.record(conn, ref, METHODS, claims)
        if done.status != "stale":  # else the new revision is inferred by the next run
            await queries.put_inference(
                conn,
                subject,
                space_key=None if embedder is None else embedder.space.key,
                extraction_id=None if record is None else record.extraction_id,
                targets_digest=digest,
                method_version=METHOD_VERSION,
            )
    return compared


async def _infer_source(env: Env, embedder: Embedder | None, source_id: UUID) -> None:
    async with env.connect() as conn:
        if not await queries.source_enabled(conn, source_id):
            return
        space_key = None
        if embedder is not None:
            space_key = embedder.space.key
            async for subject in _pending(conn, source_id, space_key):
                record = await _record_of(conn, subject)
                await embedding_inference.ensure_vector(conn, env.store, embedder, subject, record)
        compared = 0
        finished = False
        async for subject in _pending(conn, source_id, space_key):
            if finished and compared >= MAX_COMPARISONS:
                return
            compared += await _infer(env, conn, embedder, subject)
            finished = True


def build_handler(env: Env, embedder: Embedder | None) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``infer_relationships`` jobs; without an embedder only ``co_reference``."""

    async def handle(job: Job) -> None:
        await _infer_source(env, embedder, trigger_payload(job).source_id)

    return handle
