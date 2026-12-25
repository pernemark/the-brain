"""What one read of stored parts allocates, and what it costs in CPU (M07-13 criterion 8): run as
``python -m tests.extraction.parts_memory`` in a fresh interpreter, it prints one JSON object. The
parts are made first and are not counted; the store gives a new copy of a blob at each ``get``, as
a real store does. All content is synthetic."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
import tracemalloc
from collections.abc import Callable
from typing import Any
from uuid import UUID

from brain.extraction import parts_calc
from brain.extraction.anchors import Anchor, PageAnchor, SheetAnchor
from brain.extraction.document import Document, Element
from brain.extraction.excerpt_calc import Excerpt, NoExcerpt
from brain.extraction.parts_excerpt import parts_excerpt_for
from brain.extraction.records import RevisionExtraction
from tests.extraction.codec_memory import WIDE, blank_column

MIB = 1024 * 1024
HASH = "0" * 64
LIMIT = parts_calc.TEXT_PART_CHARS


class _Stored:
    """The parts of one document: the rows as the reader asks for them, and the blobs."""

    def __init__(self, document: Document) -> None:
        self.parts = parts_calc.parts_of(document, HASH)
        self.blobs = {hashlib.sha256(part.data).hexdigest(): part.data for part in self.parts}
        self.rows = sorted(
            (part.kind, part.position, 1, hashlib.sha256(part.data).hexdigest())
            for part in self.parts
        )
        self.asked: list[str] = []

    async def execute(self, *_: object) -> _Stored:
        return self

    async def fetchall(self) -> list[tuple[str, int, int, str]]:
        return self.rows

    async def get(self, content_hash: str) -> bytes:
        self.asked.append(content_hash)
        return bytes(bytearray(self.blobs[content_hash]))

    def kinds(self) -> dict[str, int]:
        return {kind: sum(1 for p in self.parts if p.kind == kind) for kind in parts_calc.KINDS}

    def text_asked(self) -> int:
        text = {row[3] for row in self.rows if row[0] == "text"}
        return len(text & set(self.asked))

    async def read(self, anchor: Anchor | None, start: int = 0) -> Excerpt | NoExcerpt | None:
        record = RevisionExtraction(
            UUID(int=1), UUID(int=2), "extracted", UUID(int=3), None, "fake", "1", HASH
        )
        self.asked = []

        async def inline(work: Callable[[Any], Any], value: Any) -> Any:
            return work(value)

        return await parts_excerpt_for(
            self,  # type: ignore[arg-type]
            self,
            record,
            anchor,
            start=start,
            limit=LIMIT,
            max_failures=100,
            work=inline,
        )


def _paged(pages: int, per_page: int, characters: int) -> Document:
    return Document(
        "paged",
        tuple(
            Element("text", PageAnchor(page, page), None, ("word " * characters)[:characters])
            for page in range(1, pages + 1)
            for _ in range(per_page)
        ),
    )


def _cells(rows: int, name: Callable[[int], str], text: str = "x") -> Document:
    return Document(
        "sheets",
        tuple(
            Element(
                "sheet",
                SheetAnchor(name(row), row, row % 2 + 1, row, row % 2 + 1),
                None,
                "",
                rows=((text,),),
            )
            for row in range(1, rows + 1)
        ),
    )


def _half_sheet() -> Document:
    """20,000 rows, every second one empty, a sheet element for each that is not."""
    return Document(
        "sheets",
        tuple(
            Element("sheet", SheetAnchor("S", row, 1, row, 3), None, "", rows=(("abc", "de", "f"),))
            for row in range(1, 20_001, 2)
        ),
    )


def _long_names(sheets: int) -> Document:
    """A sheet for each element, its name the longest there is."""
    return _cells(sheets, lambda row: f"{row:06d}".ljust(255, "漢"))


def _entries(parts: list[parts_calc.Part]) -> int:
    """The entries of the first ``elements`` part, a full one."""
    data = next(part.data for part in parts if part.kind == "elements")
    return int(data.split(b"\n")[1].split(b" ")[2])


def _large(first: str) -> Document:
    return Document(
        "sheets",
        tuple(
            Element(
                "sheet",
                SheetAnchor("S", row, row % 2 + 1, row, row % 2 + 1),
                None,
                "",
                rows=((first + "a" * 999,),),
            )
            for row in range(1, 16_001)
        ),
    )


def _documents() -> dict[str, tuple[Callable[[], Document], list[Anchor | None]]]:
    """Each with its places: the whole, one element, every element, every second element."""
    sheet: list[Anchor | None] = [
        None,
        SheetAnchor("S", 7, 2, 7, 2),  # one element
        SheetAnchor("S", 1, 1, 1_048_576, 16_384),  # every element
        SheetAnchor("S", 1, 2, 1_048_576, 2),  # every second element: a column
    ]
    return {
        "pdf": (lambda: _paged(1000, 4, 1000), [None, PageAnchor(500, 500), PageAnchor(1, 1000)]),
        "sheet": (_half_sheet, [None, sheet[1], sheet[2], sheet[3]]),
        "elements": (lambda: _cells(200_000, lambda _: "S"), sheet),
        # 16 million characters, and the same with a character of each element outside the Basic
        # Multilingual Plane, so that every part of it takes four bytes a character.
        "large": (lambda: _large("a"), sheet),
        "wide": (lambda: _large(WIDE), sheet),
    }


async def _peak(stored: _Stored, anchor: Anchor | None, start: int = 0) -> tuple[float, Any]:
    tracemalloc.start()
    try:
        made = await stored.read(anchor, start)
        return tracemalloc.get_traced_memory()[1] / MIB, made
    finally:
        tracemalloc.stop()


async def _cpu(stored: _Stored, anchor: Anchor) -> float:
    begun = time.process_time()
    await stored.read(anchor)
    return time.process_time() - begun


async def measure() -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, (make, places) in _documents().items():
        stored = _Stored(make())
        peaks, asked = [], []
        for anchor in places:
            peak, made = await _peak(stored, anchor)
            assert isinstance(made, Excerpt), made
            assert made.text
            peaks.append(round(peak, 2))
            asked.append(stored.text_asked())
        result[name] = {"peak": peaks, "text_parts": asked, "kinds": stored.kinds()}
    # As many as fit in 64 parts, each of them full, and one sheet more.
    per_part = _entries(_Stored(_long_names(1000)).parts)
    for label, sheets in (("at_64", per_part * 64), ("at_65", per_part * 64 + 1)):
        stored = _Stored(_long_names(sheets))
        last = SheetAnchor(f"{sheets:06d}".ljust(255, "漢"), 1, 1, 1_048_576, 2)
        peak, made = await _peak(stored, last)
        result[label] = {
            "peak": round(peak, 2),
            "parts": stored.kinds()["elements"],
            "answer": made.reason if isinstance(made, NoExcerpt) else "excerpt",
            "asked": len(stored.asked),
        }
    return result


async def cpu() -> dict[str, float]:
    dearest = blank_column(2 * MIB)
    from brain.extraction.document_codec import decode

    everywhere = SheetAnchor("S", 1, 1, 1_048_576, 16_384)
    ranges = _Stored(_cells(200_000, lambda _: "S"))
    most = 64 * _entries(_Stored(_long_names(1000)).parts)
    full = _Stored(_long_names(most))
    last = SheetAnchor(f"{most:06d}".ljust(255, "漢"), 1, 1, 1_048_576, 2)
    made: dict[str, float] = {"decode": 1e9, "ranges": 1e9, "names": 1e9}
    for _ in range(3):
        begun = time.process_time()
        decode(dearest)
        made["decode"] = min(made["decode"], time.process_time() - begun)
        made["ranges"] = min(made["ranges"], await _cpu(ranges, everywhere))
        made["names"] = min(made["names"], await _cpu(full, last))
    made["names_parts"] = full.kinds()["elements"]
    return made


if __name__ == "__main__":
    print(json.dumps(asyncio.run({"memory": measure, "cpu": cpu}[sys.argv[1]]())))
