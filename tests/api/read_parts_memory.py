"""What one read of a document from its parts allocates (M10-15 criterion 9): run as
``python -m tests.api.read_parts_memory`` in a fresh interpreter, it prints the peaks in MiB, by
document, of the whole and of places. The database is stubbed, so it needs no service; the store
wrapper, the decoding thread, the excerpts and the body are those of the route. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import json
import tracemalloc
from typing import Any
from uuid import UUID

from brain.api.read_calc import MAX_MISSING, answer
from brain.api.read_store import (
    MAX_RESULT_BYTES,
    MAX_SOURCE_BYTES,
    DecodeThread,
    ReadOnlyStore,
)
from brain.extraction import Anchor, Excerpt, excerpts
from brain.extraction.records import RevisionExtraction, RevisionSource
from tests.api.test_envelope import context
from tests.api.test_read_calc import facts
from tests.extraction.parts_memory import HASH, LIMIT, MIB, _documents, _Stored

ID = UUID(int=1)


async def peak(stored: _Stored, anchor: Anchor | None) -> float:
    async def source_for(*_: Any) -> RevisionSource:
        return RevisionSource("application/x-a", "", 0)

    async def extraction_for(*_: Any) -> RevisionExtraction:
        return RevisionExtraction(ID, ID, "extracted", ID, None, "x", "1", HASH)

    async def blob_size(*_: Any) -> int:
        return 20 * MIB

    module: Any = excerpts
    module.source_for, module.any_extraction_for = source_for, extraction_for
    module.blob_size = blob_size
    store, decoder = ReadOnlyStore(stored), DecodeThread()
    tracemalloc.start()
    try:
        found = await excerpts.text_for(
            stored,  # type: ignore[arg-type]  # it gives the rows
            store,
            ID,
            anchor,
            limit=LIMIT,
            max_failures=MAX_MISSING,
            max_result_bytes=MAX_RESULT_BYTES,
            max_source_bytes=MAX_SOURCE_BYTES,
            work=decoder.work,
        )
        assert isinstance(found, Excerpt), found
        assert found.text
        assert answer(context(), facts(), found, partial=False)
        return round(tracemalloc.get_traced_memory()[1] / MIB, 2)
    finally:
        tracemalloc.stop()


async def main() -> dict[str, list[float]]:
    made = {}
    for name in ("pdf", "large"):
        make, places = _documents()[name]
        stored = _Stored(make())
        made[name] = [await peak(stored, anchor) for anchor in places]
    return made


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main())))
