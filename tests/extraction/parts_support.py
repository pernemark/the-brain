"""Records with stored results, and their parts, for the tests of M07-13. The database, the rows and
the job's code are real; the store is the world's. All content is synthetic."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from brain.extraction import extraction_store, parts_job, parts_store
from brain.extraction.anchors import Anchor, PageAnchor
from brain.extraction.document import Document, Element
from brain.extraction.document_codec import encode
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt
from brain.extraction.extraction_store import Limits, Pending, RecordKey
from brain.extraction.parts_excerpt import parts_excerpt_for
from brain.extraction.records import (
    EXTRACTION_MEDIA_TYPE,
    RevisionExtraction,
    any_extraction_for,
)
from brain.extraction.result import ExtractionResult
from tests.extraction.job_support import PLAIN, World

WHOLE = 100_000


@dataclass
class Made:
    """A revision whose record has a stored result of ``document``."""

    source: UUID
    asset: UUID
    revision: UUID
    record: RevisionExtraction
    document: Document | None


def pages(*texts: str) -> Document:
    """A paged document with one element a page."""
    elements = (
        Element("text", PageAnchor(n, n), None, text) for n, text in enumerate(texts, start=1)
    )
    return Document("paged", tuple(elements))


async def stored(
    world: World,
    outcome: Document | bytes,
    *,
    source: UUID | None = None,
    item: str | None = None,
    kind: str = "added",
    selection: str = "",
) -> Made:
    """An item with an ``extracted`` record whose result is ``outcome``, a document or the very
    bytes to store, and no parts: what every result is before this item."""
    source = source or await world.source()
    item = item or uuid4().hex
    content = uuid4().hex.encode()
    asset, revision = await world.add(source, item, content, kind=kind)
    ((content_hash,),) = await world.rows(
        "SELECT content_hash FROM asset_revisions WHERE id = %s", revision
    )
    if isinstance(outcome, Document):
        result = encode(ExtractionResult(content_hash, PLAIN, "fake", "1", outcome))
    else:
        result = outcome
    blob = await world.store.put(result, EXTRACTION_MEDIA_TYPE)
    async with world.connect() as conn:
        key = RecordKey(content_hash, PLAIN, "fake", "1")
        record = await extraction_store.insert(
            conn, key, Limits(1, 1), reason=None, result_hash=blob.content_hash
        )
        await extraction_store.write_link(
            conn,
            Pending(revision, asset, content_hash, PLAIN, None),
            selection=selection,
            outcome="extracted",
            extraction_id=record.id,
        )
        found = await any_extraction_for(conn, revision)
    assert found is not None
    return Made(source, asset, revision, found, outcome if isinstance(outcome, Document) else None)


async def make(world: World, source: UUID) -> None:
    """The second walk of the ``extract`` job."""
    await parts_job.make_parts(world.env, source)


async def rows(world: World, record: RevisionExtraction) -> list[tuple[str, int, int, str]]:
    assert record.extraction_id is not None
    async with world.connect() as conn:
        return await parts_store.rows_of(conn, record.extraction_id)


async def read(
    world: World,
    record: RevisionExtraction,
    anchor: Anchor | None = None,
    *,
    start: int = 0,
    limit: int = WHOLE,
    max_failures: int = 100,
    **more: Any,
) -> Excerpt | NoExcerpt | None:
    async with world.connect() as conn:
        return await parts_excerpt_for(
            conn,
            world.store,
            record,
            anchor,
            start=start,
            limit=limit,
            max_failures=max_failures,
            **more,
        )
