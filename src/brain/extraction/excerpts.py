"""The excerpt of a revision, from its stored extraction (``docs/work/M07-7.md`` decision 6).

Keyed on a revision id, never on a hash. **This read decides no access.** A caller that serves a
subject asks ``brain.permissions`` about the revision's asset first. Nothing here logs.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Any, Literal
from uuid import UUID

import psycopg

from brain.core.content_store import ContentStore
from brain.extraction.anchors import Anchor
from brain.extraction.excerpt_calc import Excerpt, check_range, excerpt_at
from brain.extraction.records import extraction_for, load_document
from brain.extraction.slices import off_loop

NoExcerptReason = Literal[
    "not_extracted", "extraction_failed", "no_extractor", "result_lost", "nothing_there"
]


@dataclass(frozen=True, slots=True, repr=False)
class FoundExcerpt:
    """The excerpt and the immutable extraction record it was taken from."""

    excerpt: Excerpt
    extraction_id: UUID

    def __repr__(self) -> str:
        return f"FoundExcerpt(extraction_id={self.extraction_id})"


@dataclass(frozen=True, slots=True)
class NoExcerpt:
    """Why there is none. ``not_extracted`` also answers for a revision that is not the current
    one of a live asset. ``failure`` is the recorded reason of ``extraction_failed`` alone."""

    reason: NoExcerptReason
    failure: str | None = None


async def excerpt_for(
    conn: psycopg.AsyncConnection[Any],
    store: ContentStore,
    revision_id: UUID,
    anchor: Anchor,
    *,
    start: int = 0,
    limit: int,
) -> FoundExcerpt | NoExcerpt:
    """The excerpt of the revision at ``anchor``, as :func:`excerpt_at` gives it, or why there is
    none. **It decides no access.** A store that cannot be reached raises, as everywhere."""
    check_range(start, limit)
    record = await extraction_for(conn, revision_id)
    if record is None:
        return NoExcerpt("not_extracted")
    if record.outcome == "failed":
        return NoExcerpt("extraction_failed", record.reason)
    if record.outcome == "no_extractor" or record.extraction_id is None:
        return NoExcerpt("no_extractor")
    document = await load_document(store, record)
    if document is None:
        return NoExcerpt("result_lost")
    excerpt = await off_loop(partial(excerpt_at, anchor=anchor, start=start, limit=limit), document)
    if excerpt is None:
        return NoExcerpt("nothing_there")
    return FoundExcerpt(excerpt, record.extraction_id)
