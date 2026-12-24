"""The excerpt of a revision, from its stored extraction (``docs/work/M07-7.md`` decision 6), and
the text of a revision at a range, from its source bytes or its extraction
(``docs/work/M10-4.md`` decisions 4, 5 and 7).

Keyed on a revision id, never on a hash. **These reads decide no access.** A caller that serves a
subject asks ``brain.permissions`` about the revision's asset first. Nothing here logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any, Final, Literal
from uuid import UUID

import psycopg

from brain.extraction.anchors import Anchor, LineAnchor
from brain.extraction.document_policy import essence_of
from brain.extraction.excerpt_calc import Excerpt, check_range, excerpt_at, piece_of
from brain.extraction.extraction_store import blob_size
from brain.extraction.line_cut_calc import lines_at
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.records import (
    Blobs,
    any_extraction_for,
    document_in,
    extraction_for,
    load_result,
    load_source,
    source_for,
)
from brain.extraction.slices import OffLoop, off_loop
from brain.extraction.text_decode_policy import decode_text
from brain.extraction.text_extractors import CodeExtractor, TextExtractor

NoExcerptReason = Literal[
    "not_extracted",
    "extraction_failed",
    "no_extractor",
    "result_lost",
    "source_lost",
    "not_text",
    "too_large",
    "nothing_there",
]
# Their text is given as it is, not as blocks.
_WHOLE: Final = (
    TextExtractor.media_types | CodeExtractor.media_types | MarkdownExtractor.media_types
)
_LINED: Final = CodeExtractor.media_types | {"application/octet-stream"}


@dataclass(frozen=True, slots=True, repr=False)
class FoundExcerpt:
    """The excerpt and the immutable extraction record it was taken from."""

    excerpt: Excerpt
    extraction_id: UUID

    def __repr__(self) -> str:
        return f"FoundExcerpt(extraction_id={self.extraction_id})"


@dataclass(frozen=True, slots=True)
class NoExcerpt:
    """Why there is none. ``not_extracted`` also answers for a revision that is not one of those
    asked for (the current one of a live asset, or with ``older`` any fetched one). ``failure`` is
    the recorded reason of ``extraction_failed`` alone."""

    reason: NoExcerptReason
    failure: str | None = None


def _stored_excerpt(
    result: bytes, anchor: Anchor | None, start: int, limit: int
) -> Excerpt | NoExcerpt:
    """The excerpt of a stored result. The document lives only in here: it needs many times the
    memory of its stored form."""
    document = document_in(result)
    if document is None:
        return NoExcerpt("result_lost")
    return excerpt_at(document, anchor, start=start, limit=limit) or NoExcerpt("nothing_there")


async def excerpt_for(
    conn: psycopg.AsyncConnection[Any],
    store: Blobs,
    revision_id: UUID,
    anchor: Anchor | None,
    *,
    start: int = 0,
    limit: int,
    older: bool = False,
    max_bytes: int | None = None,
    work: OffLoop = off_loop,
) -> FoundExcerpt | NoExcerpt:
    """The excerpt of the revision at ``anchor``, as :func:`excerpt_at` gives it, or why there is
    none. **It decides no access.** A store that cannot be reached raises, as everywhere.

    ``older`` answers for any fetched revision of a live asset, not only the current one. With
    ``max_bytes`` a stored result over that size, by the ledger, is ``too_large`` and not loaded.
    ``work`` decodes the result and cuts the excerpt, in one call, off the event loop."""
    check_range(start, limit)
    record = await (any_extraction_for if older else extraction_for)(conn, revision_id)
    if record is None:
        return NoExcerpt("not_extracted")
    if record.outcome == "failed":
        return NoExcerpt("extraction_failed", record.reason)
    if record.outcome == "no_extractor" or record.extraction_id is None:
        return NoExcerpt("no_extractor")
    if max_bytes is not None:
        size = None if record.result_hash is None else await blob_size(conn, record.result_hash)
        if size is None:
            return NoExcerpt("result_lost")
        if size > max_bytes:
            return NoExcerpt("too_large")
    result = await load_result(store, record)
    if result is None:
        return NoExcerpt("result_lost")
    made: Excerpt | NoExcerpt = await work(
        partial(_stored_excerpt, anchor=anchor, start=start, limit=limit), result
    )
    return made if isinstance(made, NoExcerpt) else FoundExcerpt(made, record.extraction_id)


def _source_excerpt(
    content: bytes, lines: LineAnchor | None, start: int, limit: int
) -> Excerpt | NoExcerpt:
    """The text of ``content``, or of its ``lines``: exactly as decoded."""
    text = decode_text(content)
    if text is None:
        return NoExcerpt("not_text")
    if lines is not None:
        found = lines_at(text, lines)
        if found is None:
            return NoExcerpt("nothing_there")
        text, lines = found
    piece = piece_of(text, start, limit)
    return NoExcerpt("nothing_there") if piece is None else Excerpt(piece[0], lines, (), piece[1])


async def text_for(
    conn: psycopg.AsyncConnection[Any],
    store: Blobs,
    revision_id: UUID,
    anchor: Anchor | None,
    *,
    start: int = 0,
    limit: int,
    max_result_bytes: int,
    max_source_bytes: int,
    work: OffLoop = off_loop,
) -> Excerpt | NoExcerpt:
    """The text of any fetched revision of a live asset at ``anchor``, or of all of it (``None``),
    or why there is none. **It decides no access**, and an older revision is answered too.

    Lines, and the whole of a plain text, source code or Markdown item, are its source text, exactly
    as decoded: for an HTML page the lines hold its markup. They need no extraction. Everything else
    is the excerpt of the stored extraction. ``work`` decodes and cuts, off the event loop.

    Two bounds, since a stored result costs many times the memory of a source text of its size: a
    source over ``max_source_bytes`` and a result over ``max_result_bytes``, by the ledger, are
    ``too_large`` and not loaded."""
    check_range(start, limit)
    source = await source_for(conn, revision_id)
    if source is None:
        return NoExcerpt("not_extracted")
    kind = essence_of(source.media_type) or ""
    if isinstance(anchor, LineAnchor):
        if not (kind.startswith("text/") or kind in _LINED):
            return NoExcerpt("nothing_there")
    elif anchor is not None or kind not in _WHOLE:
        found = await excerpt_for(
            conn,
            store,
            revision_id,
            anchor,
            start=start,
            limit=limit,
            older=True,
            max_bytes=max_result_bytes,
            work=work,
        )
        return found.excerpt if isinstance(found, FoundExcerpt) else found
    if source.size is None:
        return NoExcerpt("source_lost")
    if source.size > max_source_bytes:
        return NoExcerpt("too_large")
    content = await load_source(store, source)
    if content is None:
        return NoExcerpt("source_lost")
    made: Excerpt | NoExcerpt = await work(
        partial(_source_excerpt, lines=anchor, start=start, limit=limit), content
    )
    return made
