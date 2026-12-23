"""The ``extract`` pipeline job: stored blobs become extraction records (M07-2).

Level-triggered and idempotent (``brain.core.job_registry``): for the job's source it takes every
current fetched revision of a live asset that has no link for its current extractor selection, never
a run's change list. A revision's *selection* is the candidate list for its media type essence as
``name@version`` entries followed by the limits that apply, so adding, removing or re-versioning an
adapter, or changing a limit, makes exactly the revisions it concerns pending again.

Candidates run in order and the first document wins; every attempt is recorded under (blob, essence,
name, version) and reused from then on, so one blob is extracted once however many assets hold it.
When all fail the revision carries the primary's failure. ``encrypted`` and an input over
``max_item_bytes`` end the fallback instead and are the outcome (``stops_fallback``, M07-4). A
record is never changed. A failure that depends on a limit (``too_large``, ``timeout``) is recorded
with the limits that applied, so only those are tried again when a limit changes; every other record
is reused without reading the blob.

A failure of an adapter is a record, never a job failure. A store or database failure, a missing
source blob or ``ExtractorUnavailable`` (an adapter's service is out, M07-4) fails the job, which is
retried. Database transactions are short and hold nothing while
an adapter runs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

import psycopg

from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction import extraction_store as store
from brain.extraction.document_codec import encode
from brain.extraction.document_policy import essence_of, stops_fallback
from brain.extraction.extractor import ExtractionRequest, Extractors, SelectedExtractor
from brain.extraction.extractor_guard import run
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import off_loop

JOB_KIND = "extract"
JOB_AFTER = AFTER_RUN
PAGE = 500
EXTRACT_TIMEOUT = 300.0


def selection_of(candidates: tuple[SelectedExtractor, ...], limits: store.Limits) -> str:
    """``name@version`` entries joined by ``,``, then ``;limits=<bytes>/<milliseconds>``; empty
    with no candidate, since ``no_extractor`` depends on no limit."""
    if not candidates:
        return ""
    names = ",".join(f"{item.name}@{item.version}" for item in candidates)
    return f"{names};limits={limits.max_item_bytes}/{limits.timeout_ms}"


class _Blob:
    """The source blob of one revision, read at most once and only if a candidate must run."""

    def __init__(self, env: Env, content_hash: str) -> None:
        self._env = env
        self._content_hash = content_hash
        self._content: bytes | None = None

    async def too_large(self, conn: psycopg.AsyncConnection[Any]) -> bool:
        size = await store.blob_size(conn, self._content_hash)
        return size is not None and size > self._env.settings.max_item_bytes

    async def content(self) -> bytes:
        if self._content is None:
            self._content = await self._env.store.get(self._content_hash)
        return self._content


async def _attempt(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    selected: SelectedExtractor,
    key: store.RecordKey,
    media_type: str,
    blob: _Blob,
    limits: store.Limits,
) -> store.StoredRecord:
    """The record of one candidate for one blob: the one there is, or a new one."""
    found = await store.find(conn, key, limits)
    if found is not None:
        return found
    if await blob.too_large(conn):
        return await store.insert(conn, key, limits, reason="too_large", result_hash=None)
    request = ExtractionRequest(await blob.content(), media_type)
    result = await run(
        selected, request, max_bytes=env.settings.max_item_bytes, timeout=EXTRACT_TIMEOUT
    )
    if type(result.outcome) is ExtractionFailure:
        reason = result.outcome.reason
        return await store.insert(conn, key, limits, reason=reason, result_hash=None)
    stored = await env.store.put(await off_loop(encode, result), EXTRACTION_MEDIA_TYPE)
    return await store.insert(conn, key, limits, reason=None, result_hash=stored.content_hash)


async def _extract_revision(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    pending: store.Pending,
    candidates: tuple[SelectedExtractor, ...],
    limits: store.Limits,
) -> None:
    primary: store.StoredRecord | None = None
    winner: store.StoredRecord | None = None
    media_type = pending.media_type
    if candidates and media_type is not None:
        essence = essence_of(media_type)
        assert essence is not None  # a candidate takes it
        blob = _Blob(env, pending.content_hash)
        for selected in candidates:
            key = store.RecordKey(pending.content_hash, essence, selected.name, selected.version)
            record = await _attempt(env, conn, selected, key, media_type, blob, limits)
            primary = primary or record
            if record.status == "extracted":
                winner = record
                break
            over = record.reason == "too_large" and await blob.too_large(conn)
            if stops_fallback(record.reason, over):
                winner = record  # the outcome is this failure, not the primary's
                break
    chosen = winner or primary
    await store.write_link(
        conn,
        pending,
        selection=selection_of(candidates, limits),
        outcome="no_extractor" if chosen is None else chosen.status,
        extraction_id=None if chosen is None else chosen.id,
    )


async def _extract_source(env: Env, extractors: Extractors, source_id: UUID) -> None:
    limits = store.Limits(env.settings.max_item_bytes, round(EXTRACT_TIMEOUT * 1000))
    async with env.connect() as conn:  # the batch connection; `put` opens the second one
        if not await store.source_enabled(conn, source_id):
            return
        after: UUID | None = None
        while page := await store.revision_page(conn, source_id, after, PAGE):
            for pending in page:
                media_type = pending.media_type
                candidates = () if media_type is None else extractors.candidates(media_type)
                if pending.selection != selection_of(candidates, limits):
                    await _extract_revision(env, conn, pending, candidates, limits)
            after = page[-1].revision_id


def build_handler(env: Env, extractors: Extractors) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``extract`` jobs, over the adapters of the deployment."""

    async def handle(job: Job) -> None:
        await _extract_source(env, extractors, trigger_payload(job).source_id)

    return handle
