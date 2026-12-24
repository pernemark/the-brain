"""What decoding a stored result adds to a process (M07-12 criteria 4 and 5): run as
``python -m tests.extraction.codec_memory BLOB TIMES`` in a fresh interpreter, it prints the peak
over the idle process in MiB. The stored bytes are read after the idle figure, so they count."""

from __future__ import annotations

import sys
from pathlib import Path

from brain.extraction import Document, Element, ExtractionResult, SheetAnchor, decode, encode

WIDE = "\U0001f333"
"""One character outside the Basic Multilingual Plane: a text that holds it takes four bytes a
character."""


def column(first: str, rows: int) -> bytes:
    """A stored result of one column of cells, blank after the first."""
    cells = ((first,), *((("",),) * (rows - 1)))
    sheet = Element("sheet", SheetAnchor("S", 1, 1, rows, 1), None, "", rows=cells)
    return encode(ExtractionResult("0" * 64, "text/x-a", "fake", "1", Document("sheets", (sheet,))))


def blank_column(size: int) -> bytes:
    """The dearest document for each stored byte: a column of blank cells, its text wide."""
    overhead = len(column(WIDE, 2)) - 5  # each blank row is stored in five bytes: [""],
    return column(WIDE, (size - overhead) // 5)


def resident(name: str) -> float:
    """``VmRSS`` or ``VmHWM`` of this process, in MiB."""
    lines = Path("/proc/self/status").read_text().splitlines()
    return next(int(line.split()[1]) for line in lines if line.startswith(name)) / 1024


def measure(blob: str, times: int) -> float:
    idle = resident("VmRSS")
    data = Path(blob).read_bytes()
    for _ in range(times):
        decode(data)
    return resident("VmHWM") - idle


if __name__ == "__main__":
    print(measure(sys.argv[1], int(sys.argv[2])))
