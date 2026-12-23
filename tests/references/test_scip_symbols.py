"""SCIP symbols and ranges, pure (M09-7 criteria 4 and 5). Synthetic values only."""

from __future__ import annotations

import time
import tracemalloc

import pytest

from brain.core.text_policy import MAX_KEY_BYTES
from brain.extraction import LineAnchor
from brain.extraction.anchors import MAX_LINE
from brain.references import Reference, parse_scip
from brain.references.scip_symbol_calc import classify_symbol, line_span
from tests.references.scip_support import document, index, length_delimited, occurrence

RUN = "semanticdb maven maven/org.example/demo 1.0.0 org/example/Demo#run()."
TYPE = "semanticdb maven . . org/example/Demo#"


@pytest.mark.parametrize("symbol", [RUN, TYPE, "a  b c d e f", "a b  c d e f"])
def test_global_symbols_are_kept_as_written(symbol: str) -> None:
    assert classify_symbol(symbol.encode()) == (symbol, None)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"local 3", "local"),
        (b"local x y", "local"),
        (b"local", "symbol"),
        (b"local ", "symbol"),
        (b"a b c d", "symbol"),  # four parts and no descriptor
        (b"a b c d ", "symbol"),  # trailing space only
        (b"a  b c d e", "symbol"),  # scheme "a b", then no descriptor
        (b"a b c", "symbol"),
        (b" b c d e", "symbol"),  # empty scheme
        (b"a  c d e", "symbol"),  # an escaped space is not a part end
        (b"a  b  c  d  e", "symbol"),
        (b"a  ", "symbol"),
        (b"a b  c d", "symbol"),
        (b"a  b c  d", "symbol"),
        (b"a b c d e\n", "symbol"),
        (b"a b\x00c d e", "symbol"),
        (b"a b c d e\x7f", "symbol"),
        (b"a b c d \xc2\x85", "symbol"),
        (b"a b c d \xff", "symbol"),
        (b"", "symbol"),
        (b"a b c d e" + b"x" * MAX_KEY_BYTES, "too_long"),
    ],
)
def test_other_symbols_are_dropped(raw: bytes, reason: str) -> None:
    assert classify_symbol(raw) == (None, reason)


def test_symbol_length_bound() -> None:
    limit = MAX_KEY_BYTES - 5
    prefix = b"a b c d "
    fits = prefix + b"x" * (limit - len(prefix))
    assert classify_symbol(fits) == (fits.decode(), None)
    assert classify_symbol(fits + b"x") == (None, "too_long")
    ref = Reference("scip_reference", "scip:" + fits.decode(), LineAnchor(1, 1))
    assert len(ref.target.encode()) == MAX_KEY_BYTES


def parsed(values: tuple[int, ...]) -> tuple[tuple[Reference, ...], dict[str, int]]:
    data = index([document("A.java", [occurrence(values, RUN)])])
    doc = parse_scip(data).documents[0][1]
    return doc.references, dict(doc.dropped)


def test_ranges_become_lines() -> None:
    assert line_span((0, 1, 2)) == (1, 1)
    assert line_span((4, 3, 9)) == (5, 5)
    assert line_span((4, 3, 6, 1)) == (5, 7)
    assert line_span((4, 3, 4, 3)) == (5, 5)
    assert parsed((0, 1, 2))[0][0].anchor == LineAnchor(1, 1)
    assert parsed((9, 0, 12, 5))[0][0].anchor == LineAnchor(10, 13)
    assert line_span((MAX_LINE - 1, 0, 1)) == (MAX_LINE, MAX_LINE)


@pytest.mark.parametrize(
    "values",
    [
        (),
        (1,),
        (1, 2),
        (1, 2, 3, 4, 5),
        (1, 2, 3, 4, 5, 6),
        (1, 5, 2),  # end before start on one line
        (3, 0, 2, 0),  # end line before start line
        (3, 5, 3, 4),  # end before start on one line
        (-1 & (2**64 - 1), 0, 1),  # a negative int32
        (0, -1 & (2**64 - 1), 1),
        (0, 0, -1 & (2**64 - 1)),
        (0, 2**31, 2**31),
        (MAX_LINE, 0, 1),
        (0, 0, MAX_LINE, 0),
    ],
)
def test_invalid_ranges_are_dropped(values: tuple[int, ...]) -> None:
    refs, dropped = parsed(values)
    assert refs == ()
    assert dropped == {"range": 1}


def test_a_range_of_a_million_values_is_dropped_fast() -> None:
    packed = length_delimited(1, b"\x01" * 1_000_000)
    data = index([document("A.java", [packed + length_delimited(2, RUN.encode())])])
    started = time.perf_counter()
    tracemalloc.start()
    try:
        result = parse_scip(data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert time.perf_counter() - started < 2
    assert peak < 16 * 1024 * 1024
    assert result.documents[0][1].dropped == (("range", 1),)


def test_unpacked_range_over_five_values_is_dropped() -> None:
    data = index([document("A.java", [occurrence((0,) * 9, RUN, packed=False)])])
    assert parse_scip(data).documents[0][1].dropped == (("range", 1),)


def test_symbol_is_checked_before_range() -> None:
    data = index(
        [
            document(
                "A.java",
                [
                    occurrence((0, 0, 1), "local 3"),
                    occurrence((0, 0, 1), None),
                    occurrence((0, 0, 1), b""),
                    occurrence((0, 0, 1), b"\xff\xff"),
                    occurrence((0, 0, 1), "a b c d e" + "x" * MAX_KEY_BYTES),
                    occurrence((), "local 3"),
                ],
            )
        ]
    )
    doc = parse_scip(data).documents[0][1]
    assert doc.references == ()
    assert doc.dropped == (("local", 2), ("symbol", 3), ("too_long", 1))
