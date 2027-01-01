"""The child's bounds and the wire to the parent (M07-5 decisions 4 and 9; pure)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from brain.extraction import (
    Document,
    ExtractionError,
    ExtractionFailure,
    anchor_text,
    docling_blocks_calc,
)
from brain.extraction import docling_wire as wire
from brain.extraction.docling_blocks_calc import Block, Lost, bounded


def text(value: str, anchor: str = "section=0") -> Block:
    return Block("text", anchor, None, None, value)


def test_blank_blocks_are_dropped_and_bad_text_is_lost() -> None:
    table = Block("table", "section=0", None, None, "", (("",),))
    blocks, lost, cut = bounded([text("  "), table, text("\x00"), text("\ud800"), text("kept")])
    assert [b.text for b in blocks] == ["kept"]
    assert [p.reason for p in lost] == ["unsupported", "unsupported"]
    assert cut is None


@pytest.mark.parametrize(
    ("name", "value"),
    [("MAX_ELEMENTS", 2), ("MAX_DOCUMENT_CHARS", 5), ("MAX_PART_FAILURES", 2)],
)
def test_a_bound_of_the_document_stops_with_one_trailing_failure(
    name: str, value: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(docling_blocks_calc, name, value)
    pulled: list[int] = []

    def items() -> Any:
        for number in range(1, 10):
            pulled.append(number)
            anchor = f"slide={number}"
            yield Lost(anchor, "unreadable") if name == "MAX_PART_FAILURES" else text("ab", anchor)

    blocks, lost, cut = bounded(items())
    assert lost[-1] == Lost(f"slide={len(pulled)}", "too_large")
    assert cut == f"slide={len(pulled)}"
    assert len(pulled) < 9  # read no further
    assert len(blocks) + len(lost) - 1 == len(pulled) - 1


def test_a_table_over_the_cell_bound_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(docling_blocks_calc, "MAX_TABLE_CELLS", 1)
    table = Block("table", "section=0", None, None, "", (("a", "b"),))
    assert bounded([table]) == ([], [Lost("section=0", "too_large")], None)


def test_the_wire_builds_the_document_it_was_given() -> None:
    blocks = [
        Block("heading", "section=1", "section=1", 1, "One"),
        Block("table", "section=1", "section=1", None, "", (("a",), ())),
    ]
    made = wire.decode_answer(
        wire.encode_document("sections", blocks, [Lost("section=1", "too_large")])
    )
    assert type(made) is Document
    assert [anchor_text(e.anchor) for e in made.elements] == ["section=1", "section=1"]
    assert made.elements[1].rows == (("a",), ())
    assert made.part_failures[0].reason == "too_large"
    assert wire.decode_answer(wire.encode_failure("corrupt")) == ExtractionFailure("corrupt")


ELEMENT = {"kind": "text", "anchor": "lines=1", "section": None, "level": None, "text": "t"}
GOOD = {"layout": "lines", "elements": [{**ELEMENT, "rows": None}], "failures": []}


@pytest.mark.parametrize(
    "answer",
    [
        [],
        {"layout": "lines"},
        {**GOOD, "extra": 1},
        {**GOOD, "layout": "paged"},
        {**GOOD, "elements": {}},
        {**GOOD, "elements": [ELEMENT]},
        {**GOOD, "elements": [{**ELEMENT, "rows": "ab"}]},
        {**GOOD, "elements": [{**ELEMENT, "rows": None, "section": "lines=1"}]},
        {**GOOD, "elements": [{**ELEMENT, "rows": None, "anchor": "lines=01"}]},
        {**GOOD, "failures": [{"anchor": "lines=1", "reason": "made up"}]},
        {"failure": "made up"},
    ],
)
def test_a_malformed_answer_raises(answer: object) -> None:
    assert type(wire.decode_answer(json.dumps(GOOD).encode())) is Document
    with pytest.raises(ExtractionError):
        wire.decode_answer(json.dumps(answer).encode())
