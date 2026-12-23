"""Reads of a revision's extraction, for the indexer, the parsers, excerpts and ``read``.

Keyed on a revision id, never on a hash: blobs are shared between revisions of different
permissions. **These reads decide no access.** A caller that serves a subject asks
``brain.permissions`` about the revision's asset first.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError, ContentStore
from brain.extraction.document import Document
from brain.extraction.document_codec import decode
from brain.extraction.errors import DocumentDecodeError
from brain.extraction.slices import off_loop

EXTRACTION_MEDIA_TYPE = "application/vnd.brain.extraction+json"

_READ = (
    "SELECT r.id, a.id, l.outcome, l.extraction_id, e.reason, e.extractor, e.extractor_version, "
    "e.result_hash "
    "FROM revision_extractions l "
    "JOIN asset_revisions r ON r.id = l.revision_id "
    "JOIN assets a ON a.id = r.asset_id AND a.current_revision_id = r.id "
    "LEFT JOIN extractions e ON e.id = l.extraction_id "
    "WHERE l.revision_id = %s AND a.deleted_at IS NULL AND r.crawl_status = 'fetched'"
)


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


async def load_document(store: ContentStore, record: RevisionExtraction) -> Document | None:
    """The document of an ``extracted`` record; ``None`` if its blob is gone or does not decode.
    A store that cannot be reached raises, as everywhere."""
    if record.outcome != "extracted" or record.result_hash is None:
        return None
    try:
        outcome = (await off_loop(decode, await store.get(record.result_hash))).outcome
    except (BlobNotFound, ContentIntegrityError, DocumentDecodeError):
        return None
    return outcome if type(outcome) is Document else None
