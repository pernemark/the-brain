"""The second walk of the ``extract`` job: the parts of large stored results
(``docs/work/M07-13.md`` decisions 3 and 6). No adapter runs here and nothing is extracted again.

For every record over ``PARTS_FROM_BYTES``, by the ledger, that a fetched revision of a live asset
of the source uses, an older revision too, and that has no set of the present format or one with a
part the ledger does not know: the result is loaded, decoded and cut off the event loop, stored part
by part, and the rows are written in one transaction. One result at a time.

A run that ends in the middle leaves blobs without rows, and the next begins that record again. A
result that is missing, damaged or does not decode is a warning and does not fail the job. A store
or database that cannot be reached fails it, as everywhere. After ``PARTS_RUN_SECONDS`` no further
result is begun, so that the followers of the job are not held up for long.
"""

from __future__ import annotations

import logging
import time
from functools import partial
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core.content_store import BlobNotFound, ContentIntegrityError
from brain.core.engine_env import Env
from brain.extraction import parts_calc, parts_store
from brain.extraction.extraction_store import source_enabled
from brain.extraction.parts_calc import Part
from brain.extraction.records import document_in
from brain.extraction.slices import off_loop

PARTS_MEDIA_TYPE: Final = "application/vnd.brain.extraction-part"
PARTS_RUN_SECONDS = 600.0

_log = logging.getLogger(__name__)


def _cut(result: bytes, result_hash: str) -> list[Part] | None:
    """The parts of a stored result; ``None`` if it does not decode. The document lives only in
    here."""
    document = document_in(result)
    return None if document is None else parts_calc.parts_of(document, result_hash)


def _not_made(extraction_id: UUID, reason: str) -> None:
    fields = {"extraction_id": str(extraction_id), "reason": reason}
    _log.warning("extraction_parts_not_made", extra={"fields": fields})


async def _make(
    env: Env, conn: psycopg.AsyncConnection[Any], extraction_id: UUID, result_hash: str
) -> None:
    """Make the set of one record."""
    try:
        result = await env.store.get(result_hash)
    except BlobNotFound:
        return _not_made(extraction_id, "result_missing")
    except ContentIntegrityError:
        return _not_made(extraction_id, "result_damaged")
    parts = await off_loop(partial(_cut, result_hash=result_hash), result)
    del result
    if parts is None:
        return _not_made(extraction_id, "result_not_decodable")
    rows: list[tuple[str, int, str]] = []
    for part in parts:
        stored = await env.store.put(part.data, PARTS_MEDIA_TYPE)
        rows.append((part.kind, part.position, stored.content_hash))
    # A record that was purged meanwhile gets no row; its blobs go with a later purge.
    await parts_store.write(conn, extraction_id, parts_calc.PARTS_FORMAT, rows)


async def make_parts(env: Env, source_id: UUID) -> None:
    """Make the sets that the records of the source still need."""
    async with env.connect() as conn:  # `put` opens the second connection
        if not await source_enabled(conn, source_id):
            return
        found = await parts_store.wanted(
            conn, source_id, parts_calc.PARTS_FROM_BYTES, parts_calc.PARTS_FORMAT
        )
        wanted = [row for row in found if row[2] <= parts_calc.PARTS_TO_BYTES]
        if len(wanted) < len(found):
            fields = {"source_id": str(source_id), "results": len(found) - len(wanted)}
            _log.warning("extraction_results_too_large_for_parts", extra={"fields": fields})
        until = time.monotonic() + PARTS_RUN_SECONDS
        for number, (extraction_id, result_hash, _) in enumerate(wanted):
            if number and time.monotonic() >= until:
                break
            await _make(env, conn, extraction_id, result_hash)
