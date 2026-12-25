"""How much memory reads add to a process: run as ``python -m tests.api.read_memory ROUNDS FILE...``
in a fresh interpreter, it prints the peak over the idle process in MiB. In each round the files are
read at once: ``result`` is a stored result, ``text`` a source text read from its second line on.

They are blobs at the bounds of ``read``. The ledger reads are stubbed, so it needs no service; the
store wrapper, the decoding thread and the excerpts are those of the route.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import brain.api.app  # noqa: F401  (what the process holds when it is idle)
from brain.api.read_store import (
    MAX_RESULT_BYTES,
    MAX_SOURCE_BYTES,
    DecodeThread,
    ReadOnlyStore,
)
from brain.extraction import Excerpt, LineAnchor, excerpts
from brain.extraction.records import RevisionExtraction, RevisionSource

REVISIONS = {"result": UUID(int=1), "text": UUID(int=2)}


class Files:
    async def get(self, key: str, /) -> bytes:
        return await asyncio.to_thread(Path(key).read_bytes)


def resident(name: str) -> float:
    """``VmRSS`` or ``VmHWM`` of this process, in MiB."""
    lines = Path("/proc/self/status").read_text().splitlines()
    return next(int(line.split()[1]) for line in lines if line.startswith(name)) / 1024


async def main(rounds: int, names: list[str]) -> float:
    async def source_for(_: Any, revision: UUID) -> RevisionSource:
        if revision == REVISIONS["result"]:
            return RevisionSource("application/x-a", "", 0)
        return RevisionSource("text/plain", "text", Path("text").stat().st_size)

    async def extraction_for(_: Any, revision: UUID) -> RevisionExtraction:
        return RevisionExtraction(
            revision, revision, "extracted", revision, None, "x", "1", "result"
        )

    async def blob_size(_: Any, key: str) -> int:
        return Path(key).stat().st_size

    async def no_parts(*_: Any, **__: Any) -> None:
        """The dearest read: the result is loaded whole."""

    module: Any = excerpts
    module.source_for, module.any_extraction_for = source_for, extraction_for
    module.blob_size, module.parts_excerpt_for = blob_size, no_parts
    store, decoder, none = ReadOnlyStore(Files()), DecodeThread(), None

    async def read(name: str) -> None:
        found = await excerpts.text_for(
            none,  # type: ignore[arg-type]  # no statement is sent
            store,
            REVISIONS[name],
            LineAnchor(2, 10_000_000) if name == "text" else None,
            limit=100_000,
            max_failures=100,
            max_result_bytes=MAX_RESULT_BYTES,
            max_source_bytes=MAX_SOURCE_BYTES,
            work=decoder.work,
        )
        assert isinstance(found, Excerpt), found

    idle = resident("VmRSS")
    for _ in range(rounds):
        await asyncio.gather(*(read(name) for name in names))
    return resident("VmHWM") - idle


if __name__ == "__main__":
    print(asyncio.run(main(int(sys.argv[1]), sys.argv[2:])))
