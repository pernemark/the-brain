"""The exact lines of a text (M10-4 decision 4 and criterion 6), pure. Synthetic words only."""

from __future__ import annotations

import random

import pytest

from brain.extraction import Document, LineAnchor
from brain.extraction import line_cut_calc as cut
from brain.extraction.line_blocks_calc import Builder, PlainScanner, line_count, line_slices
from brain.extraction.line_cut_calc import lines_at

ODD = "one\rstill one\x0cand\u2028more\x85so\x0b\x1c\r\n\n three\r\n\nfive"


@pytest.mark.parametrize("step", [1, 3, cut._STEP])
def test_every_range_is_the_pieces_split_at_the_newline(
    monkeypatch: pytest.MonkeyPatch, step: int
) -> None:
    monkeypatch.setattr(cut, "_STEP", step)
    chosen = random.Random(7)
    made = ["".join(chosen.choice("ab\n\r\u2028") for _ in range(40)) for _ in range(20)]
    for text in (ODD, ODD + "\n", "\n", "x", "\n\n", *made):
        lines = text.split("\n")
        expected = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
        assert line_count(text) == len(expected)
        for first in range(1, len(expected) + 1):
            for last in range(first, len(expected) + 3):
                end = min(last, len(expected))
                assert lines_at(text, LineAnchor(first, last)) == (
                    "".join(expected[first - 1 : end]),
                    LineAnchor(first, end),
                )
        assert lines_at(text, LineAnchor(len(expected) + 1, len(expected) + 5)) is None


def test_an_empty_text_has_no_line() -> None:
    assert lines_at("", LineAnchor(1, 1)) is None


def test_the_lines_are_those_the_document_is_anchored_by() -> None:
    builder = Builder(line_count(ODD))
    scanner = PlainScanner(builder)
    for number, line in enumerate((one for group in line_slices(ODD) for one in group), start=1):
        scanner.feed(number, line)
    scanner.close()
    document: Document = builder.document()

    assert [element.anchor for element in document.elements] == [
        LineAnchor(1, 1),
        LineAnchor(3, 3),
        LineAnchor(5, 5),
    ]
    for element in document.elements:
        assert isinstance(element.anchor, LineAnchor)
        found = lines_at(ODD, element.anchor)
        assert found is not None
        assert found[0].removesuffix("\n").removesuffix("\r") == element.text
