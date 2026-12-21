"""The wire-format reader of SCIP indexes (M09-7 criterion 3). Synthetic bytes only."""

from __future__ import annotations

import contextlib
import random
import time
import tracemalloc

import pytest

from brain.extraction import LineAnchor
from brain.references import (
    MAX_SCIP_BYTES,
    MAX_SCIP_DOCUMENTS,
    ParseRefused,
    Reference,
    parse_scip,
    scip_wire,
)
from tests.references.scip_support import (
    document,
    index,
    length_delimited,
    noise,
    number,
    occurrence,
    tag,
    varint,
)

SYMBOL = "a b c d e"
OCC_PACKED = "0a0300010212096120622063206420651801"
DOC = "0a06412e6a6176611212" + OCC_PACKED
HAND = bytes.fromhex("121c" + DOC)
EXPECTED = Reference("scip_definition", "scip:a b c d e", LineAnchor(1, 1))


def refused(data: bytes) -> str:
    with pytest.raises(ParseRefused) as caught:
        parse_scip(data)
    assert str(caught.value) == "the document was refused"
    return caught.value.reason


def test_hand_written_bytes() -> None:
    assert parse_scip(b"").documents == ()
    assert parse_scip(b"").dropped == ()
    result = parse_scip(HAND)
    assert [(path, doc.references) for path, doc in result.documents] == [("A.java", (EXPECTED,))]
    unpacked = "08000801080212096120622063206420651801"
    doc = "0a06412e6a6176611213" + unpacked
    assert parse_scip(bytes.fromhex("121d" + doc)) == result


def test_encoder_gives_the_hand_written_bytes() -> None:
    packed = occurrence((0, 1, 2), SYMBOL, 1)
    assert index([document("A.java", [packed])]) == HAND
    unpacked = occurrence((0, 1, 2), SYMBOL, 1, packed=False)
    assert parse_scip(index([document("A.java", [unpacked])])) == parse_scip(HAND)


def test_unknown_fields_of_every_wire_type_are_skipped() -> None:
    occ = (
        noise()
        + length_delimited(1, b"\x00\x01\x02")
        + noise()
        + length_delimited(2, SYMBOL.encode())
        + noise()
        + number(3, 1)
        + noise()
    )
    body = noise() + length_delimited(1, b"A.java") + noise() + length_delimited(2, occ) + noise()
    data = noise() + length_delimited(2, body) + noise()
    assert parse_scip(data) == parse_scip(HAND)


def test_a_wrong_wire_type_for_a_known_field() -> None:
    bad_occurrences = [
        length_delimited(2, SYMBOL.encode()) + length_delimited(3, b"\x01"),
        number(2, 1),
        tag(1, 1) + b"\x00" * 8,
    ]
    for occ in bad_occurrences:
        assert refused(document("A.java", [occ])) == "not_protobuf"
    assert refused(number(2, 1)) == "not_protobuf"
    assert refused(length_delimited(2, number(1, 5))) == "not_protobuf"
    assert refused(length_delimited(2, number(2, 5))) == "not_protobuf"


def test_unknown_field_with_a_known_number_elsewhere_is_skipped() -> None:
    # Field 1 of Index is metadata and field 3 external_symbols: skipped, whatever they hold.
    assert parse_scip(number(1, 5) + length_delimited(3, b"\xff\xff")).documents == ()


@pytest.mark.parametrize(
    "data",
    [
        b"\x78" + b"\xff" * 10 + b"\x01",  # a varint of 11 bytes
        b"\x78" + b"\xff" * 9 + b"\x02",  # a tenth byte above 1
        b"\x78" + b"\x80" * 10,  # ten bytes, all with the continuation bit
        b"\x00\x00",  # field number 0
        b"\x7b",  # wire type 3 (start group)
        b"\x7c",  # wire type 4 (end group)
        b"\x7e\x00",  # wire type 6
        b"\x7f\x00",  # wire type 7
        b"\x7a" + varint(2**63) + b"x",  # a length of 2**63
        b"\x7a\x02\x00",  # one byte past the end
        b"\x7d\x00\x00\x00",  # a 32-bit field cut short
        b"\x79" + b"\x00" * 7,  # a 64-bit field cut short
        b"\x78",  # a tag with no value
        b"\xff",  # a truncated tag
        varint((1 << 29) << 3),  # a field number over 2**29 - 1
    ],
)
def test_malformed_input_is_refused(data: bytes) -> None:
    assert refused(data) == "not_protobuf"


def test_tenth_byte_of_one_is_accepted() -> None:
    assert parse_scip(b"\x78" + b"\xff" * 9 + b"\x01").documents == ()


def test_a_length_must_fit_its_enclosing_message() -> None:
    # The occurrence claims more bytes than its document holds; the bytes exist in the index.
    inner = length_delimited(2, SYMBOL.encode())
    lying = tag(2, 2) + varint(len(inner) + 8) + inner
    first = length_delimited(2, lying)
    assert refused(first + document("B.java", [occurrence((0, 0, 1), SYMBOL)])) == "not_protobuf"
    # The same shape one level up: a document claims more than the index holds.
    assert refused(tag(2, 2) + varint(5) + b"\x00") == "not_protobuf"


def test_every_proper_prefix_of_an_index_is_refused() -> None:
    for end in range(1, len(HAND)):
        assert refused(HAND[:end]) == "not_protobuf"


def test_a_range_cut_inside_a_packed_value() -> None:
    assert refused(document("A.java", [occurrence((), SYMBOL) + tag(1, 2) + b"\x01\x80"])) == (
        "not_protobuf"
    )


def build_nested(total: int, depth: int) -> bytes:
    """One unknown field of ``total`` bytes, holding a message nested ``depth`` levels deep."""
    padding = total - 1
    headers: list[bytes] = []
    size = 0
    for _ in range(depth):
        header = b"\x0a" + varint(size)
        headers.append(header)
        size += len(header)
    padding -= size + len(varint(total))
    body = b"".join(reversed(headers)) + b"\x00" * padding
    return b"\x7a" + varint(len(body)) + body


def _timed(data: bytes) -> float:
    started = time.perf_counter()
    parse_scip(data)
    return time.perf_counter() - started


def test_skipped_fields_cost_nothing_in_time_or_memory() -> None:
    sixty = 60 * 1024 * 1024
    text = document("A.java", [], length_delimited(5, b"x" * sixty))
    nested = build_nested(sixty, 1_000_000)
    assert len(nested) < MAX_SCIP_BYTES
    for data in (text, nested):
        assert _timed(data) < 2
        tracemalloc.start()
        try:
            parse_scip(data)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert peak < 16 * 1024 * 1024


def test_size_bound() -> None:
    header = b"\x7a" + varint(MAX_SCIP_BYTES - 5)
    fill = MAX_SCIP_BYTES - len(header)
    exact = header + b"\x00" * fill
    assert len(exact) == MAX_SCIP_BYTES
    assert parse_scip(exact).documents == ()
    assert refused(exact + b"\x00") == "too_large"


def test_not_bytes_is_refused() -> None:
    class Sub(bytes):
        pass

    for data in (bytearray(HAND), Sub(HAND), memoryview(HAND), None, "x"):
        assert refused(data) == "too_large"  # type: ignore[arg-type]


def test_document_bound() -> None:
    empty = b"\x12\x00"
    result = parse_scip(empty * MAX_SCIP_DOCUMENTS)
    assert result.dropped == (("path", MAX_SCIP_DOCUMENTS),)
    assert refused(empty * (MAX_SCIP_DOCUMENTS + 1)) == "too_many_elements"


def test_occurrence_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scip_wire, "MAX_SCIP_OCCURRENCES", 3)
    occ = occurrence((0, 0, 1), SYMBOL)
    three = index([document("A.java", [occ, occ]), document("B.java", [occ])])
    assert len(parse_scip(three).documents) == 2
    four = index([document("A.java", [occ, occ]), document("B.java", [occ, occ])])
    assert refused(four) == "too_many_elements"


def _valid() -> bytes:
    occs = [occurrence((n, 2, 6), f"x y z 1 Type{n}#", 1 if n % 2 else 0) for n in range(6)]
    return index([document("src/A.java", occs), document("src/B.java", occs[:2], noise())])


def test_fuzz_never_raises_anything_else() -> None:
    rng = random.Random(20260101)
    for _ in range(2000):
        data = bytes(rng.randrange(256) for _ in range(rng.randrange(0, 80)))
        with contextlib.suppress(ParseRefused):
            parse_scip(data)
    valid = _valid()
    parse_scip(valid)
    for _ in range(2000):
        mutated = bytearray(valid)
        mutated[rng.randrange(len(mutated))] = rng.randrange(256)
        with contextlib.suppress(ParseRefused):
            parse_scip(bytes(mutated))
