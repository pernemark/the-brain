"""How much memory reads add to a process: run as ``python -m tests.api.read_memory SHEET TEXT
PAIRS`` in a fresh interpreter, it prints the peak over the idle process in MiB.

The two files are blobs at the bound of ``read``. The ledger reads are stubbed, so it needs no
service; the store wrapper, the decoding thread and the excerpts are those of the route.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import brain.api.app  # noqa: F401  (what the process holds when it is idle)
from brain.api.read_store import MAX_READ_BYTES, DecodeThread, ReadOnlyStore
from brain.extraction import Excerpt, LineAnchor, excerpts
from brain.extraction.records import RevisionExtraction, RevisionSource

SHEET, TEXT = UUID(int=1), UUID(int=2)


class Files:
    def __init__(self, sheet: str, text: str) -> None:
        self.paths = {"sheet": Path(sheet), "text": Path(text)}

    async def get(self, key: str, /) -> bytes:
        return await asyncio.to_thread(self.paths[key].read_bytes)


def resident(name: str) -> float:
    """``VmRSS`` or ``VmHWM`` of this process, in MiB."""
    lines = Path("/proc/self/status").read_text().splitlines()
    return next(int(line.split()[1]) for line in lines if line.startswith(name)) / 1024


async def main(sheet: str, text: str, pairs: int) -> float:
    files = Files(sheet, text)

    async def source_for(_: Any, revision: UUID) -> RevisionSource:
        size = files.paths["text"].stat().st_size
        return RevisionSource("text/plain" if revision == TEXT else "application/x-a", "text", size)

    async def extraction_for(_: Any, revision: UUID) -> RevisionExtraction:
        return RevisionExtraction(
            revision, revision, "extracted", revision, None, "x", "1", "sheet"
        )

    async def blob_size(_: Any, key: str) -> int:
        return files.paths[key].stat().st_size

    module: Any = excerpts
    module.source_for, module.any_extraction_for = source_for, extraction_for
    module.blob_size = blob_size
    store, decoder, none = ReadOnlyStore(files), DecodeThread(), None

    async def read(revision: UUID) -> None:
        found = await excerpts.text_for(
            none,  # type: ignore[arg-type]  # no statement is sent
            store,
            revision,
            LineAnchor(1, 10_000_000) if revision == TEXT else None,
            limit=100_000,
            max_bytes=MAX_READ_BYTES,
            work=decoder.work,
        )
        assert isinstance(found, Excerpt), found

    idle = resident("VmRSS")
    for _ in range(pairs):
        await asyncio.gather(read(SHEET), read(TEXT))
    return resident("VmHWM") - idle


if __name__ == "__main__":
    print(asyncio.run(main(sys.argv[1], sys.argv[2], int(sys.argv[3]))))
