"""The cell bound of a document (M07-5 amendment): merged cells are repeated, so a small file can
hold millions of cells. The child refuses them, the parent refuses them again, and the parent's
peak memory is measured in a process of its own."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.extraction import docling_wire as wire
from brain.extraction.docling_blocks_calc import (
    MAX_DOCUMENT_CELLS,
    Block,
    TooManyCells,
    bounded,
    over_cell_bound,
)
from brain.extraction.errors import ExtractionError
from tests.extraction import docling_inputs as inputs

_PARENT = """
import asyncio, sys
from brain.extraction.docling_extractor import DoclingExtractor
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.extractor_guard import run

async def main():
    with open(sys.argv[1], "rb") as file:
        content = file.read()
    [selected] = Extractors((DoclingExtractor(),)).candidates(sys.argv[2])
    request = ExtractionRequest(content, sys.argv[2])
    made = await run(selected, request, max_bytes=10_000_000, timeout=200)
    status = open("/proc/self/status").read()
    peak = int(status.split("VmHWM:")[1].split()[0]) // 1024
    print(getattr(made.outcome, "reason", "document"), peak)

asyncio.run(main())
"""

MERGED: dict[str, tuple[Callable[[], bytes], str, str, int]] = {
    "docx over": (lambda: inputs.merged_word(15, 100, 10_000), wire.DOCX, "extractor_error", 300),
    "docx just over": (
        lambda: inputs.merged_word(1, 51, 10_000),
        wire.DOCX,
        "extractor_error",
        300,
    ),
    "pptx over": (lambda: inputs.ragged_slides(11, 100, 1_000), wire.PPTX, "extractor_error", 300),
    "docx at the bound": (lambda: inputs.merged_word(1, 50, 10_000), wire.DOCX, "document", 400),
}


@pytest.mark.parametrize(
    ("build", "media_type", "outcome", "mebibytes"), MERGED.values(), ids=MERGED
)
def test_merged_cells_do_not_grow_the_parent(
    build: Callable[[], bytes], media_type: str, outcome: str, mebibytes: int, tmp_path: Path
) -> None:
    content = tmp_path / "input"
    content.write_bytes(build())
    done = subprocess.run(
        [sys.executable, "-c", _PARENT, str(content), media_type],
        capture_output=True,
        text=True,
        timeout=250,
        check=True,
    )
    reason, peak = done.stdout.split()

    assert reason == outcome
    assert int(peak) < mebibytes, f"the parent's peak was {peak} MiB"


def _table(rows: int, width: int) -> Block:
    return Block("table", "section=0", None, None, "", (("a",) * width,) * rows)


def test_the_cells_of_all_tables_are_counted_together() -> None:
    half = MAX_DOCUMENT_CELLS // 2
    blocks, lost = bounded([_table(half // 100, 100), _table(half // 100, 100)])
    assert (len(blocks), lost) == (2, [])
    with pytest.raises(TooManyCells):
        bounded([_table(half // 100, 100), _table(half // 100, 100), _table(1, 1)])


def test_an_empty_row_counts_as_a_cell() -> None:
    assert not over_cell_bound([[()] * MAX_DOCUMENT_CELLS])
    assert over_cell_bound([[()] * MAX_DOCUMENT_CELLS, [()]])


def test_the_child_counts_an_empty_row_as_the_parent_does() -> None:
    def table(empty: int) -> Block:
        return Block("table", "section=0", None, None, "", (("a",),) + ((),) * empty)

    assert bounded([table(MAX_DOCUMENT_CELLS - 1)])[0]
    with pytest.raises(TooManyCells):
        bounded([table(MAX_DOCUMENT_CELLS)])


def test_the_parent_refuses_an_answer_with_too_many_cells() -> None:
    """Whatever the child bounded: the answer is encoded here without :func:`bounded`."""
    at = [_table(MAX_DOCUMENT_CELLS // 1000, 1000)]
    assert wire.decode_answer(wire.encode_document("sections", at, []))
    over = wire.encode_document("sections", [*at, _table(1, 1)], [])
    with pytest.raises(ExtractionError, match="too many cells"):
        wire.decode_answer(over)
