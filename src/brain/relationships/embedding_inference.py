"""``embedding`` candidates: documents whose vectors are close in one embedding space (M09-9).

A revision has one vector per space, made from the text of its stored extraction and tagged with
that record's ``extraction_id``. The scan is exact, over the current revisions of live assets.
An extraction result that cannot be read now is not a revision without text: it raises
:class:`ResultUnreadable`, and nothing is written or deleted for the revision (M09-15).
Embedding calls run outside any database transaction. No access decision is taken.
"""

from __future__ import annotations

from uuid import UUID

from brain.core.content_store import ContentStore
from brain.core.embeddings import Embedder, embed
from brain.extraction.document import Document
from brain.extraction.records import RevisionExtraction, load_document
from brain.relationships import inference_calc as calc
from brain.relationships import inference_store as store
from brain.relationships.claims import Claim

EMBED_TIMEOUT = 60.0
EMBEDDING_MIN = 0.75
PAGE = 1000


class ResultUnreadable(Exception):
    """The stored result of an ``extracted`` record is missing, damaged or does not decode."""


async def read_document(content: ContentStore, record: RevisionExtraction) -> Document:
    """The document of an ``extracted`` record. A store that cannot be reached raises its own
    error, never :class:`ResultUnreadable`."""
    document = await load_document(content, record)
    if document is None:
        raise ResultUnreadable
    return document


def text_of(document: Document, limit: int) -> str | None:
    """The element texts in order, joined by newlines and cut; ``None`` if nothing is left."""
    text = "\n".join(element.text for element in document.elements)[:limit]
    return text if text.strip() else None


async def ensure_vector(
    conn: store.AConn,
    content: ContentStore,
    embedder: Embedder,
    subject: store.Subject,
    record: RevisionExtraction | None,
) -> tuple[float, ...] | None:
    """The revision's vector in the embedder's space, made if missing or made from another
    record. ``None``, and no stored vector, for a revision without an extracted text.
    :class:`ResultUnreadable`, and the stored vectors as they were, if its text is needed and
    cannot be read."""
    if record is None or record.outcome != "extracted" or record.extraction_id is None:
        await store.delete_vectors(conn, subject.revision_id)
        return None
    space = embedder.space
    stored = await store.vector_of(conn, subject.revision_id, space.key)
    if stored is not None and stored[0] == record.extraction_id:
        return calc.unpack(stored[1])
    text = text_of(await read_document(content, record), embedder.max_text_chars)
    if text is None:
        await store.delete_vectors(conn, subject.revision_id)
        return None
    batch = await embed(embedder, [text], "document", timeout=EMBED_TIMEOUT)
    packed = calc.pack(batch.vectors[0])
    await store.put_vector(conn, subject, space.key, space.dimension, packed, record.extraction_id)
    return calc.unpack(packed)


async def nearest(
    conn: store.AConn, space_key: str, asset_id: UUID, vector: tuple[float, ...]
) -> tuple[list[tuple[UUID, float]], int]:
    """The closest other assets at or above the threshold, and how many vectors were compared."""
    top = calc.TopK(calc.MAX_CANDIDATES)
    compared = 0
    after: UUID | None = None
    while page := await store.vector_page(conn, space_key, after, PAGE):
        for _, other, data in page:
            if other == asset_id:
                continue
            compared += 1
            score = calc.cosine(vector, calc.unpack(data))
            if score >= EMBEDDING_MIN:
                top.add(score, other)
        after = page[-1][0]
    return top.ranked(), compared


def claims_for(
    document: Document, asset_id: UUID, space_key: str, found: list[tuple[UUID, float]]
) -> list[Claim]:
    """The claims for the ``found`` assets, anchored at the first element of the subject."""
    if not found or not document.elements:
        return []
    anchor = document.elements[0].anchor
    return [
        Claim(
            asset_id,
            "related_to",
            calc.asset_key(other),
            other,
            anchor,
            "embedding",
            space_key,
            score,
        )
        for other, score in found
    ]
