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

A failure of an adapter is a record, never a job failure. A revision that cannot be extracted now
is set aside with a stall (M07-10): its adapter's service is out (``ExtractorUnavailable``), or its
source blob is missing or damaged. No link is written, no later candidate is tried and the job goes
on. A store or database failure still fails the job at once. An ``extracted`` link whose result blob
is lost is pending too, and the candidate that made the record is run again; only the recorded
result is stored (``result_not_reproduced`` otherwise).

Revisions with no stall under their selection come first, by id, then the stalled ones, oldest
attempt first. An adapter that could not be used ``OUTAGE_STOP`` times in a row is not asked again
in the run. At the end the job fails, to be retried, while a service failure is young and attempts
are left; else it completes, so that its followers run.

When the walk has ended, ``parts_job`` makes the parts of the source's large results (M07-13).

Database transactions are short and hold nothing while an adapter runs.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError, hash_bytes
from brain.core.engine_env import Env
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.extraction import extraction_stalls as stalls
from brain.extraction import extraction_store as store
from brain.extraction.document_codec import encode
from brain.extraction.document_policy import essence_of, stops_fallback
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest, Extractors, SelectedExtractor
from brain.extraction.extractor_guard import run
from brain.extraction.parts_job import make_parts
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.slices import off_loop
from brain.extraction.stall_policy import Outage, is_young

JOB_KIND = "extract"
JOB_AFTER = AFTER_RUN
PAGE = 500
EXTRACT_TIMEOUT = 300.0

_log = logging.getLogger(__name__)


class _SetAside(Exception):
    """The revision cannot be extracted now; ``extractor`` for ``service_unavailable`` only."""

    def __init__(self, reason: str, extractor: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.extractor = extractor


class _Skipped(Exception):
    """The revision needs an adapter that is not asked again in this run."""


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
            try:
                self._content = await self._env.store.get(self._content_hash)
            except BlobNotFound:
                raise _SetAside("blob_missing") from None
            except ContentIntegrityError:
                raise _SetAside("blob_damaged") from None
        return self._content


async def _call(
    env: Env, selected: SelectedExtractor, media_type: str, blob: _Blob, outage: Outage
) -> ExtractionResult:
    """Run one adapter on the source blob."""
    if outage.stopped(selected.name):
        raise _Skipped
    request = ExtractionRequest(await blob.content(), media_type)
    try:
        result = await run(
            selected, request, max_bytes=env.settings.max_item_bytes, timeout=EXTRACT_TIMEOUT
        )
    except ExtractorUnavailable:
        outage.unavailable(selected.name)
        raise _SetAside("service_unavailable", selected.name) from None
    outage.answered(selected.name)
    return result


async def _repair(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    selected: SelectedExtractor,
    record: store.StoredRecord,
    media_type: str,
    blob: _Blob,
    outage: Outage,
) -> None:
    """Store the lost result of ``record`` again; the record itself is never changed."""
    if not await blob.too_large(conn):
        result = await _call(env, selected, media_type, blob, outage)
        if type(result.outcome) is not ExtractionFailure:
            encoded = await off_loop(encode, result)
            if hash_bytes(encoded) == record.result_hash:
                await env.store.put(encoded, EXTRACTION_MEDIA_TYPE)
                return
    raise _SetAside("result_not_reproduced")


async def _attempt(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    selected: SelectedExtractor,
    key: store.RecordKey,
    media_type: str,
    blob: _Blob,
    limits: store.Limits,
    outage: Outage,
) -> store.StoredRecord:
    """The record of one candidate for one blob: the one there is, or a new one."""
    found = await store.find(conn, key, limits)
    if found is not None:
        if found.lost:
            await _repair(env, conn, selected, found, media_type, blob, outage)
        return found
    if await blob.too_large(conn):
        return await store.insert(conn, key, limits, reason="too_large", result_hash=None)
    result = await _call(env, selected, media_type, blob, outage)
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
    outage: Outage,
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
            record = await _attempt(env, conn, selected, key, media_type, blob, limits, outage)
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


class _Walk:
    """One run over a source's revisions; ``young`` says a service failure is worth a retry."""

    def __init__(self, env: Env, conn: psycopg.AsyncConnection[Any], limits: store.Limits) -> None:
        self.env = env
        self.conn = conn
        self.limits = limits
        self.outage = Outage()
        self.young = False

    async def attempt(
        self, pending: store.Pending, candidates: tuple[SelectedExtractor, ...]
    ) -> None:
        selection = selection_of(candidates, self.limits)
        try:
            await _extract_revision(
                self.env, self.conn, pending, candidates, self.limits, self.outage
            )
        except _Skipped:
            attempts = pending.stall_attempts if pending.stall_selection == selection else None
            self.young = self.young or attempts is None or is_young(attempts)
        except _SetAside as aside:
            await self._set_aside(pending, selection, aside)

    async def _set_aside(self, pending: store.Pending, selection: str, aside: _SetAside) -> None:
        attempts = await stalls.record(
            self.conn,
            asset_id=pending.asset_id,
            revision_id=pending.revision_id,
            selection=selection,
            reason=aside.reason,
            extractor=aside.extractor,
        )
        if attempts is None:
            return
        fields = {
            "revision_id": str(pending.revision_id),
            "reason": aside.reason,
            "attempts": attempts,
        }
        _log.warning("extraction_stalled", extra={"fields": fields})
        if aside.extractor is not None and is_young(attempts):
            self.young = True


async def _extract_source(env: Env, extractors: Extractors, source_id: UUID) -> bool:
    """Extract what is pending; true if a service failure is young."""
    limits = store.Limits(env.settings.max_item_bytes, round(EXTRACT_TIMEOUT * 1000))
    async with env.connect() as conn:  # the batch connection; `put` opens the second one
        if not await store.source_enabled(conn, source_id):
            return False
        await stalls.clear_obsolete(conn, source_id)
        walk = _Walk(env, conn, limits)
        stalled: list[tuple[datetime, UUID, store.Pending, tuple[SelectedExtractor, ...]]] = []
        after: UUID | None = None
        while page := await store.revision_page(conn, source_id, after, PAGE):
            for pending in page:
                media_type = pending.media_type
                candidates = () if media_type is None else extractors.candidates(media_type)
                selection = selection_of(candidates, limits)
                if pending.selection == selection and not pending.lost:
                    if pending.stall_selection is not None:
                        await stalls.clear(conn, pending.revision_id)
                elif pending.stall_selection == selection:
                    assert pending.stalled_at is not None
                    stalled.append((pending.stalled_at, pending.revision_id, pending, candidates))
                else:
                    await walk.attempt(pending, candidates)
            after = page[-1].revision_id
        for *_, pending, candidates in sorted(stalled, key=lambda item: item[:2]):
            await walk.attempt(pending, candidates)
        return walk.young


def build_handler(env: Env, extractors: Extractors) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``extract`` jobs, over the adapters of the deployment."""

    async def handle(job: Job) -> None:
        source_id = trigger_payload(job).source_id
        young = await _extract_source(env, extractors, source_id)
        await make_parts(env, source_id)  # after the adapters: one large document at a time
        if young and job.attempts < job.max_attempts:
            raise ExtractorUnavailable

    return handle
