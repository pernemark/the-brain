"""The excerpt of a revision, from its stored extraction (``docs/work/M07-7.md`` decision 6), and
the text of a revision at a range, from its source bytes or its extraction
(``docs/work/M10-4.md`` decisions 4, 5 and 7). A large extraction is read from its parts
(``docs/work/M10-15.md`` decisions 1 and 4).

Keyed on a revision id, never on a hash. **These reads decide no access.** A caller that serves a
subject asks ``brain.permissions`` about the revision's asset first. Nothing here logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.extraction import parts_calc
from brain.extraction.anchors import Anchor, LineAnchor
from brain.extraction.document_policy import essence_of
from brain.extraction.excerpt_calc import Excerpt, check_range, excerpt_at, piece_of
from brain.extraction.excerpt_calc import NoExcerpt as NoExcerpt
from brain.extraction.excerpt_calc import NoExcerptReason as NoExcerptReason
from brain.extraction.extraction_store import blob_size
from brain.extraction.line_cut_calc import lines_at
from brain.extraction.markdown_extractor import MarkdownExtractor
from brain.extraction.parts_excerpt import parts_excerpt_for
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
    max_failures: int = 100,
    older: bool = False,
    max_bytes: int | None = None,
    work: OffLoop = off_loop,
) -> FoundExcerpt | NoExcerpt:
    """The excerpt of the revision at ``anchor``, as :func:`excerpt_at` gives it, or why there is
    none. **It decides no access.** A store that cannot be reached raises, as everywhere.

    ``older`` answers for any fetched revision of a live asset, not only the current one.

    With ``max_bytes`` no stored result over that size, by the ledger, is loaded whole. One over
    ``PARTS_FROM_BYTES`` is read from its parts, whatever its size, with at most ``max_failures``
    failures. Only when its record has no set of parts is the whole result taken, or is it
    ``too_large`` over ``max_bytes``; what the parts say, a loss too, is the answer.

    ``work`` decodes and cuts, off the event loop: the result in one call, or one part at a time."""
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
        if size > parts_calc.PARTS_FROM_BYTES:
            read = await parts_excerpt_for(
                conn,
                store,
                record,
                anchor,
                start=start,
                limit=limit,
                max_failures=max_failures,
                work=work,
            )
            if read is not None:
                return _found(read, record.extraction_id)
        if size > max_bytes:
            return NoExcerpt("too_large")
    result = await load_result(store, record)
    if result is None:
        return NoExcerpt("result_lost")
    made: Excerpt | NoExcerpt = await work(
        partial(_stored_excerpt, anchor=anchor, start=start, limit=limit), result
    )
    return _found(made, record.extraction_id)


def _found(read: Excerpt | NoExcerpt, extraction_id: UUID) -> FoundExcerpt | NoExcerpt:
    return read if isinstance(read, NoExcerpt) else FoundExcerpt(read, extraction_id)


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
    extracted: bool = False,
    start: int = 0,
    limit: int,
    max_failures: int,
    max_result_bytes: int,
    max_source_bytes: int,
    work: OffLoop = off_loop,
) -> Excerpt | NoExcerpt:
    """The text of any fetched revision of a live asset at ``anchor``, or of all of it (``None``),
    or why there is none. **It decides no access**, and an older revision is answered too.

    Lines, and the whole of a plain text, source code or Markdown item, are its source text, exactly
    as decoded: for an HTML page the lines hold its markup. They need no extraction. Everything else
    is the excerpt of the stored extraction. With ``extracted`` everything is that excerpt, and the
    source is never given in its place. ``work`` decodes and cuts, off the event loop.

    Two bounds, since a stored result costs many times the memory of a source text of its size: no
    source over ``max_source_bytes`` and no result over ``max_result_bytes``, by the ledger, is
    loaded whole. Such a source is ``too_large``, and so is such a result unless it has parts
    (:func:`excerpt_for`, ``max_failures`` too)."""
    check_range(start, limit)
    source = await source_for(conn, revision_id)
    if source is None:
        return NoExcerpt("not_extracted")
    kind = essence_of(source.media_type) or ""
    lines = anchor if isinstance(anchor, LineAnchor) else None
    if lines is not None and not extracted and not (kind.startswith("text/") or kind in _LINED):
        return NoExcerpt("nothing_there")
    if extracted or (lines is None and (anchor is not None or kind not in _WHOLE)):
        found = await excerpt_for(
            conn,
            store,
            revision_id,
            anchor,
            start=start,
            limit=limit,
            max_failures=max_failures,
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
        partial(_source_excerpt, lines=lines, start=start, limit=limit), content
    )
    return made
