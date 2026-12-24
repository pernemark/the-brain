"""Reads of a revision's extraction, for the indexer, the parsers, excerpts and ``read``.

Keyed on a revision id, never on a hash: blobs are shared between revisions of different
permissions. **These reads decide no access.** A caller that serves a subject asks
``brain.permissions`` about the revision's asset first. That holds twice for those that answer for
any revision: an older one is visible exactly when its asset is visible now.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError
from brain.extraction.document import Document
from brain.extraction.document_codec import decode
from brain.extraction.errors import DocumentDecodeError
from brain.extraction.slices import off_loop

EXTRACTION_MEDIA_TYPE = "application/vnd.brain.extraction+json"

_READ_ANY = (
    "SELECT r.id, a.id, l.outcome, l.extraction_id, e.reason, e.extractor, e.extractor_version, "
    "e.result_hash "
    "FROM revision_extractions l "
    "JOIN asset_revisions r ON r.id = l.revision_id "
    "JOIN assets a ON a.id = r.asset_id "
    "LEFT JOIN extractions e ON e.id = l.extraction_id "
    "WHERE l.revision_id = %s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched'"
)
_READ = _READ_ANY + " AND a.current_revision_id = r.id"
_SOURCE = (
    "SELECT r.media_type, r.content_hash, c.size FROM asset_revisions r "
    "JOIN assets a ON a.id = r.asset_id "
    "LEFT JOIN content_objects c ON c.content_hash = r.content_hash "
    "WHERE r.id = %s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched'"
)


class Blobs(Protocol):
    """What these reads need of a ``ContentStore``: to get a blob, and nothing that writes."""

    async def get(self, content_hash: str, /) -> bytes: ...


@dataclass(frozen=True, slots=True, repr=False)
class RevisionExtraction:
    """What a revision uses: ``outcome`` is ``extracted``, ``failed`` or ``no_extractor``.
    ``extraction_id`` names the immutable record the other fields come from; it is ``None``
    exactly for ``no_extractor``."""

    revision_id: UUID
    asset_id: UUID
    outcome: str
    extraction_id: UUID | None
    reason: str | None
    extractor: str | None
    extractor_version: str | None
    result_hash: str | None

    def __repr__(self) -> str:
        return f"RevisionExtraction(revision_id={self.revision_id}, outcome={self.outcome})"


async def extraction_for(
    conn: psycopg.AsyncConnection[Any], revision_id: UUID
) -> RevisionExtraction | None:
    """The extraction of the current fetched revision of a live asset; ``None`` for any other id
    and for a revision the job has not reached."""
    row = await (await conn.execute(_READ, (revision_id,))).fetchone()
    return None if row is None else RevisionExtraction(*row)


async def any_extraction_for(
    conn: psycopg.AsyncConnection[Any], revision_id: UUID
) -> RevisionExtraction | None:
    """:func:`extraction_for` for any fetched revision of a live asset, an older one included.
    **It decides no access.**"""
    row = await (await conn.execute(_READ_ANY, (revision_id,))).fetchone()
    return None if row is None else RevisionExtraction(*row)


@dataclass(frozen=True, slots=True, repr=False)
class RevisionSource:
    """The source bytes of a revision: their media type as captured, and what the ledger says of
    their blob (``size`` is ``None`` when it has none)."""

    media_type: str | None
    content_hash: str
    size: int | None

    def __repr__(self) -> str:
        return "<RevisionSource>"


async def source_for(
    conn: psycopg.AsyncConnection[Any], revision_id: UUID
) -> RevisionSource | None:
    """The source of any fetched revision of a live asset; ``None`` for any other id. **It decides
    no access.**"""
    row = await (await conn.execute(_SOURCE, (revision_id,))).fetchone()
    return None if row is None else RevisionSource(*row)


async def load_source(store: Blobs, source: RevisionSource) -> bytes | None:
    """The bytes of ``source``; ``None`` if its blob is gone or damaged. A store that cannot be
    reached raises, as everywhere."""
    try:
        return await store.get(source.content_hash)
    except (BlobNotFound, ContentIntegrityError):
        return None


async def load_result(store: Blobs, record: RevisionExtraction) -> bytes | None:
    """The stored result of an ``extracted`` record, for :func:`document_in`; ``None`` if its blob
    is gone or damaged. A store that cannot be reached raises, as everywhere."""
    if record.outcome != "extracted" or record.result_hash is None:
        return None
    try:
        return await store.get(record.result_hash)
    except (BlobNotFound, ContentIntegrityError):
        return None


def document_in(result: bytes) -> Document | None:
    """The document of a stored result; ``None`` if it does not decode. Pure, and long: call it
    off the event loop."""
    try:
        outcome = decode(result).outcome
    except DocumentDecodeError:
        return None
    return outcome if type(outcome) is Document else None


async def load_document(store: Blobs, record: RevisionExtraction) -> Document | None:
    """The document of an ``extracted`` record; ``None`` if its blob is gone or does not decode.
    A store that cannot be reached raises, as everywhere."""
    result = await load_result(store, record)
    return None if result is None else await off_loop(document_in, result)
