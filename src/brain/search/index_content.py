"""The documents of one asset, without their permission fields (``docs/work/M08-3.md`` 5, 7).

Content comes only from the ``extracted`` link of the asset's current revision. A result that is
gone or damaged is *lost*, not empty: the asset gets its title alone, and ``lost`` says which record
(``docs/work/M12-92.md``). Embedding goes
through ``brain.core.embeddings.embed`` only; a failure that may pass fails the job, one that the
same text would meet again is recorded as the entry's reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

from brain.core.embeddings import (
    MAX_TEXTS_PER_CALL,
    Embedder,
    EmbeddingInputError,
    EmbeddingsFailed,
    EmbeddingSpace,
    embed,
)
from brain.core.engine_env import Env
from brain.extraction.records import document_in, extraction_for, load_result
from brain.extraction.slices import off_loop
from brain.search import chunks_calc
from brain.search.index_ledger import Conn, Pending
from brain.search.search_errors import EmbeddingsUnavailable, IndexStale

logger = logging.getLogger(__name__)

EMBED_TIMEOUT: Final = 120.0
TOO_MANY_CHUNKS: Final = "too_many_chunks"
# The reasons that the same text would meet again: the asset is indexed without vectors.
_RECORDED: Final = frozenset({"rejected", "invalid_response"})


@dataclass(frozen=True, slots=True, repr=False)
class Content:
    documents: list[dict[str, Any]]
    reason: str | None
    lost: UUID | None = None  # the record whose result is gone or damaged


async def _vectors(
    embedder: Embedder, space: EmbeddingSpace, bodies: list[str]
) -> tuple[list[tuple[float, ...]] | None, str | None]:
    """The vectors of ``bodies``, or ``None`` and the reason to record."""
    vectors: list[tuple[float, ...]] = []
    for start in range(0, len(bodies), MAX_TEXTS_PER_CALL):
        piece = bodies[start : start + MAX_TEXTS_PER_CALL]
        reason: str | None = None
        other_space = False
        try:
            batch = await embed(embedder, piece, "document", timeout=EMBED_TIMEOUT)
        except EmbeddingsFailed as failed:
            reason = failed.reason
        except EmbeddingInputError:  # a defect of the chunking
            reason = "adapter_error"
        else:
            other_space = batch.space.key != space.key
            vectors.extend(batch.vectors)
        if other_space:
            raise IndexStale
        if reason in _RECORDED:
            return None, reason
        if reason is not None:
            raise EmbeddingsUnavailable
    return vectors, None


async def asset_content(
    env: Env,
    conn: Conn,
    embedder: Embedder | None,
    space: EmbeddingSpace | None,
    pending: Pending,
) -> Content:
    """The documents of ``pending``, chunk 0 first and at least one."""
    async with conn.transaction():
        record = await extraction_for(conn, pending.revision_id)
    document, lost = None, None
    if record is not None and record.outcome == "extracted":
        result = await load_result(env.store, record)
        if result is None:
            lost = record.extraction_id
            names = {"revision_id": str(pending.revision_id), "extraction_id": str(lost)}
            logger.warning("extraction_result_lost", extra={"fields": names})
        else:
            document = await off_loop(document_in, result)
    limit = chunks_calc.CHUNK_CHARS
    if embedder is not None:
        limit = min(limit, embedder.max_text_chars)
    chunks, cut = chunks_calc.chunk_document(
        document, limit=limit, max_chunks=chunks_calc.MAX_CHUNKS
    )
    title = chunks_calc.title_of(pending.title, pending.path)
    extraction_id: UUID | None = None if record is None or lost else record.extraction_id
    documents: list[dict[str, Any]] = []
    for number, chunk in enumerate(chunks):
        fields: dict[str, Any] = {
            "asset_id": str(pending.asset_id),
            "revision_id": str(pending.revision_id),
            "chunk": number,
            "anchors": list(chunk.anchors),
            "starts": list(chunk.starts),
            "title": title,
            "path": pending.path,
            "headings": list(chunk.headings),
            "body": chunk.body,
        }
        if extraction_id is not None:
            fields["extraction_id"] = str(extraction_id)
        documents.append(fields)
    reason = TOO_MANY_CHUNKS if cut else None
    if embedder is not None and space is not None:
        filled = [fields for fields in documents if fields["body"].strip() != ""]
        vectors, failed = await _vectors(embedder, space, [fields["body"] for fields in filled])
        reason = failed or reason
        if vectors is not None:
            for fields, vector in zip(filled, vectors, strict=True):
                fields["vector"] = list(vector)
                fields["space_key"] = space.key
                fields["embed_model"] = space.model
                fields["embed_version"] = space.version
    return Content(documents, reason, lost)
