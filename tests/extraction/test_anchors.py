"""Anchors (M07-1 criteria 1 and 2): values, canonical text, parser, section paths."""

from __future__ import annotations

import random
from typing import Any, cast

import pytest

from brain.extraction import (
    Anchor,
    InvalidAnchor,
    LineAnchor,
    PageAnchor,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    anchor_text,
    parse_anchor,
    section_paths,
)

LONG_255 = "n" * 255

ANCHORS: list[Anchor] = [
    PageAnchor(3, 3),
    PageAnchor(3, 4),
    PageAnchor(1, 100_000),
    SlideAnchor(7, False),
    SlideAnchor(7, True),
    SectionAnchor((2, 1, 3)),
    SectionAnchor((1,)),
    SectionAnchor((0,)),
    LineAnchor(10, 24),
    LineAnchor(10, 10),
    SheetAnchor("Sheet1", 1, 1, 20, 4),
    SheetAnchor("Sheet1", 1, 1, 1, 1),
    SheetAnchor("A!B", 1, 1, 2, 2),
    SheetAnchor("50%", 1, 1, 2, 2),
    SheetAnchor("a/b", 1, 1, 2, 2),
    SheetAnchor("x!A1:B2", 1, 1, 2, 2),
    SheetAnchor("notes", 1, 1, 2, 2),
    SheetAnchor("  x", 1, 1, 2, 2),
    SheetAnchor("\u00c5 \u00e4", 1, 1, 2, 2),
    SheetAnchor("a#b=c:d", 3, 27, 1_048_576, 16_384),
    SheetAnchor(LONG_255, 1, 1, 2, 2),
    SheetAnchor("\U0001f600", 1, 26, 1, 28),
]


@pytest.mark.parametrize("anchor", ANCHORS, ids=lambda a: anchor_text(a)[:40])
def test_round_trip(anchor: Any) -> None:
    text = anchor_text(anchor)
    assert text.isascii()
    assert parse_anchor(text) == anchor


def test_texts_of_distinct_anchors_are_distinct() -> None:
    texts = [anchor_text(a) for a in ANCHORS]
    assert len(set(texts)) == len(texts)


def test_canonical_forms() -> None:
    assert anchor_text(PageAnchor(3, 3)) == "page=3"
    assert anchor_text(PageAnchor(3, 4)) == "page=3-4"
    assert anchor_text(SlideAnchor(7, True)) == "slide=7/notes"
    assert anchor_text(SectionAnchor((2, 1, 3))) == "section=2.1.3"
    assert anchor_text(LineAnchor(10, 24)) == "lines=10-24"
    assert anchor_text(SheetAnchor("A!B", 1, 1, 20, 4)) == "sheet=A%21B!A1:D20"
    assert anchor_text(SheetAnchor("S", 5, 27, 5, 27)) == "sheet=S!AA5"
    assert anchor_text(SheetAnchor("\u00e5 x", 1, 1, 1, 1)) == "sheet=%C3%A5%20x!A1"


def test_sheet_name_of_256_characters_is_refused() -> None:
    with pytest.raises(InvalidAnchor):
        SheetAnchor("n" * 256, 1, 1, 1, 1)


BAD_TEXTS = [
    "page=03",
    "page=4-3",
    "page=3-3",
    "page=0",
    "page=100001",
    "page=3\n",
    "Page=3",
    "page=",
    "slide=7/Notes",
    "slide=07",
    "section=1..2",
    "section=1.2.3.4.5.6.7",
    "section=00",
    "section=0.1",
    "section=1.0",
    "section=-0",
    "section=0.0",
    "lines=5-5",
    "lines=2-1",
    "lines=10000001",
    "sheet=S!A1:A1",
    "sheet=S!a1",
    "sheet=S!A01",
    "sheet=S!A1:B",
    "sheet=S!B2:A1",
    "sheet=S!ZZZ1",
    "sheet=S!A1048577",
    "sheet=a%2fb!A1",
    "sheet=a%2Fb%!A1",
    "sheet=a%zz!A1",
    "sheet=a%C3!A1",
    "sheet=%41!A1",
    "sheet=a b!A1",
    "sheet=a!b!A1",
    "sheet=a:b!A1",
    "sheet=\u00e5!A1",
    "sheet=%00!A1",
    "sheet=%20%20!A1",
    "sheet=S!A1\n",
    "page=" + "9" * 5000,
    "",
    "unknown=1",
]


@pytest.mark.parametrize("text", BAD_TEXTS)
def test_parser_refuses_non_canonical_text(text: str) -> None:
    with pytest.raises(InvalidAnchor):
        parse_anchor(text)


@pytest.mark.parametrize("value", [None, b"page=1", 3, ["page=1"]])
def test_parser_refuses_non_str(value: Any) -> None:
    with pytest.raises(InvalidAnchor):
        parse_anchor(value)


def test_parser_refuses_a_str_subclass() -> None:
    class Text(str):
        pass

    with pytest.raises(InvalidAnchor):
        parse_anchor(Text("page=1"))


def test_anchor_text_refuses_what_is_not_an_anchor() -> None:
    class Page(PageAnchor):
        pass

    for value in (None, "page=1", Page(1, 1)):
        with pytest.raises(InvalidAnchor):
            anchor_text(cast(Any, value))


@pytest.mark.parametrize(
    "build",
    [
        lambda v: PageAnchor(v, v),
        lambda v: LineAnchor(v, v),
        lambda v: SlideAnchor(v, False),
        lambda v: SectionAnchor((1, v)),
        lambda v: SheetAnchor("s", v, 1, v, 1),
        lambda v: SheetAnchor("s", 1, v, 1, v),
    ],
    ids=["page", "line", "slide", "section", "sheet-row", "sheet-column"],
)
@pytest.mark.parametrize("bad", [0, -1, True, 1.0, "1", None])
def test_numbers_must_be_exact_positive_ints(build: Any, bad: Any) -> None:
    with pytest.raises(InvalidAnchor):
        build(bad)


@pytest.mark.parametrize(
    ("build", "limit"),
    [
        (lambda v: PageAnchor(1, v), 100_000),
        (lambda v: SlideAnchor(v, False), 100_000),
        (lambda v: LineAnchor(1, v), 10_000_000),
        (lambda v: SectionAnchor((v,)), 200_000),
        (lambda v: SheetAnchor("s", 1, 1, v, 1), 1_048_576),
        (lambda v: SheetAnchor("s", 1, 1, 1, v), 16_384),
    ],
)
def test_each_bound_is_accepted_at_the_limit_and_refused_one_past(build: Any, limit: int) -> None:
    anchor = build(limit)
    assert parse_anchor(anchor_text(anchor)) == anchor
    with pytest.raises(InvalidAnchor):
        build(limit + 1)


def test_section_depth_and_order_bounds() -> None:
    SectionAnchor((1, 1, 1, 1, 1, 1))
    for bad in ((), (1, 1, 1, 1, 1, 1, 1), [1], (True,)):
        with pytest.raises(InvalidAnchor):
            SectionAnchor(bad)  # type: ignore[arg-type]
    for build in (lambda: PageAnchor(4, 3), lambda: LineAnchor(4, 3)):
        with pytest.raises(InvalidAnchor):
            build()
    with pytest.raises(InvalidAnchor):
        SheetAnchor("s", 2, 1, 1, 1)
    with pytest.raises(InvalidAnchor):
        SheetAnchor("s", 1, 2, 1, 1)


def test_section_zero_is_the_whole_path_or_nothing() -> None:
    assert anchor_text(SectionAnchor((0,))) == "section=0"
    assert parse_anchor("section=0") == SectionAnchor((0,))
    for bad in ((0, 1), (1, 0), (0, 0), (), (False,), (-1,), (0.0,), [0]):
        with pytest.raises(InvalidAnchor):
            SectionAnchor(bad)  # type: ignore[arg-type]


def test_slide_notes_flag_must_be_a_bool() -> None:
    for bad in (1, None, "yes"):
        with pytest.raises(InvalidAnchor):
            SlideAnchor(1, bad)  # type: ignore[arg-type]


def test_sheet_name_rules() -> None:
    class Name(str):
        pass

    for bad in ("", " ", "   ", "a\x00b", "a\nb", "a\tb", "a\ud800b", "a\u200bb", Name("x"), 1):
        with pytest.raises(InvalidAnchor):
            SheetAnchor(bad, 1, 1, 1, 1)  # type: ignore[arg-type]


def test_anchor_values_are_frozen_and_have_no_dict() -> None:
    anchor = PageAnchor(1, 2)
    with pytest.raises(AttributeError):
        anchor.first = 5  # type: ignore[misc]
    assert not hasattr(anchor, "__dict__")


def test_section_paths_examples() -> None:
    assert section_paths((1, 2, 2, 1, 3)) == ((1,), (1, 1), (1, 2), (2,), (2, 1))
    assert section_paths((2, 2, 1)) == ((1,), (2,), (3,))
    assert section_paths(()) == ()


def test_appending_a_heading_never_changes_earlier_paths() -> None:
    rng = random.Random(7)
    levels = tuple(rng.randint(1, 6) for _ in range(200))
    full = section_paths(levels)
    assert all(1 <= len(p) <= 6 for p in full)
    for n in range(len(levels) + 1):
        assert section_paths(levels[:n]) == full[:n]


@pytest.mark.parametrize("bad", [(0,), (7,), (True,), [1], (1.0,), (1, "2")])
def test_section_paths_refuse_bad_levels(bad: Any) -> None:
    with pytest.raises(InvalidAnchor):
        section_paths(bad)
