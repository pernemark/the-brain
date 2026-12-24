"""What decoding adds to a process (M07-12 criterion 5), measured in a process of its own."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.extraction import (
    Document,
    Element,
    ExtractionResult,
    SectionAnchor,
    decode,
    encode,
)
from tests.extraction.codec_memory import WIDE, blank_column, column

ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024


def empty_rows() -> bytes:
    """One MiB of empty rows, three stored bytes each and a list each when parsed."""
    overhead = len(column(WIDE, 1))
    rows = (MIB - overhead) // 3
    data = column(WIDE, 1).replace(b"]]", b"]" + b",[]" * rows + b"]", 1)
    return data.replace(b"!A1", f"!A1:A{rows + 1}".encode())


def small_elements() -> bytes:
    """Four MiB of small elements with nested section anchors: many elements, so that what is
    made for each of them shows."""
    anchors = (SectionAnchor((1, 1, 1, 1, 1, n)) for n in range(1, 34_001))
    elements = tuple(Element("text", anchor, anchor, "x") for anchor in anchors)
    document = Document("sections", elements)
    return encode(ExtractionResult("0" * 64, "text/x-a", "fake", "1", document))


# The bounds are MiB over the idle process. Measured (x86-64, CPython 3.12), with what the codec
# added before M07-12 in brackets: blank cells 27 (56), empty rows 31 (59), small elements
# 28 (55). Small elements made plain all at once add 42.
SHAPES: dict[str, tuple[Callable[[], bytes], int, int]] = {
    "blank cells, one wide": (lambda: blank_column(MIB), MIB, 40),
    "empty rows": (empty_rows, MIB, 40),
    "small elements": (small_elements, 4 * MIB, 36),
}


@pytest.mark.parametrize(("build", "size", "bound"), SHAPES.values(), ids=SHAPES)
def test_decoding_holds_a_document_once(
    build: Callable[[], bytes], size: int, bound: int, tmp_path: Path
) -> None:
    data = build()
    assert size * 0.9 < len(data) <= size * 1.01
    assert encode(decode(data)) == data
    (tmp_path / "blob").write_bytes(data)

    done = subprocess.run(
        [sys.executable, "-m", "tests.extraction.codec_memory", "blob", "1"],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert done.returncode == 0, done.stderr
    assert float(done.stdout) <= bound, f"decode added {done.stdout.strip()} MiB"
