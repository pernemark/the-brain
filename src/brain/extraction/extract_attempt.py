"""One candidate adapter on one source blob (M07-2): the record there is, a new one, or a lost
result made again. ``extract_job`` walks the revisions and writes their links.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError, hash_bytes
from brain.core.engine_env import Env
from brain.extraction import extraction_store as store
from brain.extraction.document_codec import encode
from brain.extraction.errors import ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest, SelectedExtractor
from brain.extraction.extractor_guard import run
from brain.extraction.records import EXTRACTION_MEDIA_TYPE
from brain.extraction.result import ExtractionFailure, ExtractionResult
from brain.extraction.slices import off_loop
from brain.extraction.stall_policy import Outage


class SetAside(Exception):
    """The revision cannot be extracted now; ``extractor`` for ``service_unavailable`` only."""

    def __init__(self, reason: str, extractor: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.extractor = extractor


class Skipped(Exception):
    """The revision needs an adapter that is not asked again in this run."""


class Blob:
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
                raise SetAside("blob_missing") from None
            except ContentIntegrityError:
                raise SetAside("blob_damaged") from None
        return self._content


async def call(
    env: Env,
    selected: SelectedExtractor,
    media_type: str,
    blob: Blob,
    limits: store.Limits,
    outage: Outage,
) -> ExtractionResult:
    """Run one adapter on the source blob."""
    if outage.stopped(selected.name):
        raise Skipped
    request = ExtractionRequest(await blob.content(), media_type)
    try:
        result = await run(
            selected,
            request,
            max_bytes=env.settings.max_item_bytes,
            timeout=limits.timeout_ms / 1000,
        )
    except ExtractorUnavailable:
        outage.unavailable(selected.name)
        raise SetAside("service_unavailable", selected.name) from None
    outage.answered(selected.name)
    return result


async def repair(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    selected: SelectedExtractor,
    record: store.StoredRecord,
    media_type: str,
    blob: Blob,
    limits: store.Limits,
    outage: Outage,
) -> None:
    """Store the lost result of ``record`` again; the record itself is never changed."""
    if not await blob.too_large(conn):
        result = await call(env, selected, media_type, blob, limits, outage)
        if type(result.outcome) is not ExtractionFailure:
            encoded = await off_loop(encode, result)
            if hash_bytes(encoded) == record.result_hash:
                await env.store.put(encoded, EXTRACTION_MEDIA_TYPE)
                return
    raise SetAside("result_not_reproduced")


async def _whole(env: Env, record: store.StoredRecord) -> bool:
    """Whether the record's result, if it has one, can be read and matches its hash."""
    if record.result_hash is None:
        return True
    try:
        await env.store.get(record.result_hash)
    except (BlobNotFound, ContentIntegrityError):
        return False
    return True


async def attempt(
    env: Env,
    conn: psycopg.AsyncConnection[Any],
    selected: SelectedExtractor,
    key: store.RecordKey,
    media_type: str,
    blob: Blob,
    limits: store.Limits,
    outage: Outage,
    *,
    marked: bool,
) -> store.StoredRecord:
    """The record of one candidate for one blob: the one there is, or a new one. ``marked``: the
    index job could not read the revision's result, so the one there is is read once, and made again
    unless it is whole (another revision of the same content can have had it repaired)."""
    found = await store.find(conn, key, limits)
    if found is not None:
        if found.lost or (marked and not await _whole(env, found)):
            await repair(env, conn, selected, found, media_type, blob, limits, outage)
        return found
    if await blob.too_large(conn):
        return await store.insert(conn, key, limits, reason="too_large", result_hash=None)
    result = await call(env, selected, media_type, blob, limits, outage)
    if type(result.outcome) is ExtractionFailure:
        reason = result.outcome.reason
        return await store.insert(conn, key, limits, reason=reason, result_hash=None)
    stored = await env.store.put(await off_loop(encode, result), EXTRACTION_MEDIA_TYPE)
    return await store.insert(
        conn,
        key,
        limits,
        reason=None,
        result_hash=stored.content_hash,
        pages_without_text=result.pages_without_text,
    )
