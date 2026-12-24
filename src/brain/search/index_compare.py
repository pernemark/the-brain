"""Entries that were written before writes had a version, compared with their documents once
(``docs/work/M12-75.md`` decision 6).

A late call may have left other documents than the entry says: withdrawn text, an old title, another
revision, or none. The comparison is by ids and reads no body: an extraction's record does not
change under its id. The evidence is compared with the entry's alone, never with the catalog's: each
permission read records a new one, which is the work of ``Writer.refresh``. What differs is marked,
so that the job writes it again; what is right is not written, and its vectors stay.
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import Any, Final
from uuid import UUID

from brain.permissions.index_terms_policy import FIELD_EVIDENCE
from brain.search import chunks_calc
from brain.search import index_ledger as ledger
from brain.search.bulk_calc import doc_id
from brain.search.index_sweep import documents_page
from brain.search.index_writer import Writer

logger = logging.getLogger(__name__)

PAGE: Final = 500  # entries
# Documents of one answer, which has at most `opensearch_client.MAX_RESPONSE_BYTES`. A path has at
# most `text_policy.MAX_PATH_BYTES`, a title that is missing is made of it, and JSON writes a
# control character in six bytes: 80 x 2 x 6 x 16 KiB. Count again when a bound or `_FIELDS`
# changes.
DOCUMENTS: Final = 80
_FIELDS: Final = ["asset_id", "revision_id", "extraction_id", "title", "path", FIELD_EVIDENCE]


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _expected(entry: ledger.Uncompared) -> dict[str, str | None]:
    return {
        "asset_id": str(entry.asset_id),
        "revision_id": str(entry.revision_id),
        "extraction_id": _text(entry.extraction_id),
        "title": chunks_calc.title_of(entry.title, entry.path),
        "path": entry.path,
        FIELD_EVIDENCE: _text(entry.evidence_id),
    }


async def _right(writer: Writer, page: list[ledger.Uncompared]) -> set[UUID]:
    """The assets of ``page`` of which each chunk that the entry counts is there, as it says."""
    wanted = {str(entry.asset_id): (entry, _expected(entry)) for entry in page}
    query = {"bool": {"filter": [{"terms": {"asset_id": list(wanted)}}]}}
    found: Counter[UUID] = Counter()
    after: list[Any] | None = None
    while read := await documents_page(writer, query, [*_FIELDS, "chunk"], after, DOCUMENTS):
        for id_, stored, _ in read:
            entry, expected = wanted.get(str(stored.get("asset_id")), (None, None))
            chunk = stored.get("chunk")
            if entry is None or type(chunk) is not int or not 0 <= chunk < entry.chunks:
                continue
            if id_ == doc_id(entry.asset_id, chunk) and expected == {
                name: stored.get(name) for name in _FIELDS
            }:
                found[entry.asset_id] += 1
        after = read[-1][2]
    return {entry.asset_id for entry in page if found[entry.asset_id] == entry.chunks}


async def compare(writer: Writer) -> None:
    """Compare what is left to compare of the writer's source, under the job's locks. Without such
    an entry the index is asked nothing. A job that ends in the middle leaves the rest to the
    next."""
    after: UUID | None = None
    compared = rewritten = 0
    while page := await ledger.uncompared_page(
        writer.conn, writer.source_id, after, index=writer.index, limit=PAGE
    ):
        if after is None:
            await writer.client.refresh(writer.index)  # no right document is missed
        right = await _right(writer, page)
        wrong = [entry.asset_id for entry in page if entry.asset_id not in right]
        await ledger.compared(writer.conn, list(right), wrong)
        compared += len(page)
        rewritten += len(wrong)
        after = page[-1].asset_id
    if compared:
        fields = {
            "source_id": str(writer.source_id),
            "compared": compared,
            "rewritten": rewritten,
        }
        logger.info("index_compared", extra={"fields": fields})
