"""Elements, documents, keys and results (M07-1 criteria 3 to 6)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

import pytest

from brain.extraction import (
    MAX_DOCUMENT_CHARS,
    MAX_ELEMENT_CHARS,
    MAX_ELEMENTS,
    MAX_PART_FAILURES,
    MAX_TABLE_CELLS,
    Document,
    DocumentTooLarge,
    Element,
    ExtractionFailure,
    ExtractionResult,
    InvalidDocument,
    LineAnchor,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SheetAnchor,
    SlideAnchor,
    anchor_text,
)
from tests.extraction.support import HASH, result_of, sample_documents, small_text

P1 = PageAnchor(1, 1)
S1 = SectionAnchor((1,))


def test_one_valid_element_of_each_kind() -> None:
    Element("heading", P1, S1, "H", 3)
    Element("text", LineAnchor(1, 2), None, "t")
    Element("table", SectionAnchor((1, 2)), S1, "", None, (("a", ""), ()))
    Element("notes", SlideAnchor(2, True), None, "n")
    Element("sheet", SheetAnchor("s", 1, 1, 1, 1), None, "", None, (("", "x"),))
    Element("table", P1, None, "caption", None, ())


class Str(str):
    pass


def make(*args: Any) -> Any:
    return Element(*args)


class Sub(Element):
    pass


NOTES = SlideAnchor(1, True)
SHEET = SheetAnchor("s", 1, 1, 1, 1)
BAD_ELEMENTS: dict[str, Any] = {
    "notes on a page": lambda: make("notes", P1, None, "n"),
    "text with notes anchor": lambda: make("text", NOTES, None, "n"),
    "notes with slide anchor": lambda: make("notes", SlideAnchor(1, False), None, "n"),
    "sheet on a page": lambda: make("sheet", P1, None, "", None, (("a",),)),
    "text on a sheet": lambda: make("text", SHEET, None, "x"),
    "heading level 7": lambda: make("heading", P1, None, "h", 7),
    "heading level 0": lambda: make("heading", P1, None, "h", 0),
    "heading level True": lambda: make("heading", P1, None, "h", True),
    "heading without level": lambda: make("heading", P1, None, "h"),
    "text with level": lambda: make("text", P1, None, "t", 1),
    "text with rows": lambda: make("text", P1, None, "t", None, (("a",),)),
    "table without rows": lambda: make("table", P1, None, "t"),
    "list of rows": lambda: make("table", P1, None, "t", None, [("a",)]),
    "row that is a list": lambda: make("table", P1, None, "t", None, (["a"],)),
    "cell that is an int": lambda: make("table", P1, None, "t", None, ((1,),)),
    "cell str subclass": lambda: make("table", P1, None, "", None, ((Str("a"),),)),
    "str subclass text": lambda: make("text", P1, None, Str("x")),
    "text with NUL": lambda: make("text", P1, None, "a\x00b"),
    "cell with NUL": lambda: make("table", P1, None, "", None, (("\x00",),)),
    "lone surrogate": lambda: make("text", P1, None, "\ud800"),
    "cell lone surrogate": lambda: make("table", P1, None, "", None, (("\udfff",),)),
    "blank text": lambda: make("text", P1, None, " \n\t"),
    "empty text": lambda: make("text", P1, None, ""),
    "table of empty cells": lambda: make("table", P1, None, " ", None, (("", ""),)),
    "unknown kind": lambda: make("image", P1, None, "t"),
    "kind str subclass": lambda: make(Str("text"), P1, None, "t"),
    "bytes text": lambda: make("text", P1, None, b"t"),
    "anchor not an anchor": lambda: make("text", "page=1", None, "t"),
    "section not a section": lambda: make("text", P1, P1, "t"),
    "text over the bound": lambda: make("text", P1, None, "x" * (MAX_ELEMENT_CHARS + 1)),
    "cell over the bound": lambda: make(
        "table", P1, None, "", None, (("x" * (MAX_ELEMENT_CHARS + 1),),)
    ),
    "too many cells": lambda: make("table", P1, None, "t", None, (("",) * (MAX_TABLE_CELLS + 1),)),
}


@pytest.mark.parametrize("name", list(BAD_ELEMENTS))
def test_each_element_rule_is_refused(name: str) -> None:
    with pytest.raises(InvalidDocument):
        BAD_ELEMENTS[name]()


def test_element_bounds_are_accepted_at_the_limit() -> None:
    Element("text", P1, None, "x" * MAX_ELEMENT_CHARS)
    Element("table", P1, None, "t", None, (("",) * MAX_TABLE_CELLS,))
    Element("table", P1, None, "t", None, tuple(("",) for _ in range(1000)))


def test_text_is_kept_as_extracted() -> None:
    raw = "  caf\u00e9\u00a0 e\u0301 \r\n "
    assert Element("text", P1, None, raw).text == raw


def test_element_subclass_is_refused_in_a_document() -> None:
    sub = Sub("text", P1, None, "t")
    with pytest.raises(InvalidDocument):
        Document("paged", (sub,))


def test_every_layout_is_valid_and_each_wrong_anchor_class_is_refused() -> None:
    documents = sample_documents()
    assert set(documents) == {"paged", "slides", "sections", "lines", "sheets", "empty"}
    elements = {
        "paged": small_text(),
        "slides": Element("text", SlideAnchor(1, False), None, "t"),
        "sections": Element("text", S1, None, "t"),
        "lines": Element("text", LineAnchor(1, 1), None, "t"),
        "sheets": Element("sheet", SHEET, None, "", None, (("a",),)),
    }
    for layout, element in elements.items():
        Document(layout, (element,))
        for other, wrong in elements.items():
            if other != layout:
                with pytest.raises(InvalidDocument):
                    Document(layout, (wrong,))
                with pytest.raises(InvalidDocument):
                    Document(layout, (), (PartFailure(wrong.anchor, "unreadable"),))
        Document(layout, (), (PartFailure(element.anchor, "unreadable"),))


def test_sections_layout_element_section_must_equal_its_anchor() -> None:
    Document("sections", (Element("text", S1, S1, "t"),))
    with pytest.raises(InvalidDocument):
        Document("sections", (Element("text", S1, SectionAnchor((2,)), "t"),))


S0 = SectionAnchor((0,))


def preamble_document() -> Document:
    return Document(
        "sections",
        (
            Element("text", S0, None, "first"),
            Element("text", S0, None, "second"),
            Element("heading", S1, S1, "One", 1),
            Element("text", S1, S1, "under"),
        ),
    )


def test_text_before_the_first_heading_has_section_zero() -> None:
    keys = ("section=0#1", "section=0#2", "section=1#1", "section=1#2")
    assert preamble_document().keys() == keys
    only = Document("sections", (Element("text", S0, None, "no heading at all"),))
    assert only.keys() == ("section=0#1",)
    Document("sections", (), (PartFailure(S0, "unreadable"),))


def test_appending_a_heading_after_the_preamble_keeps_the_keys() -> None:
    before = preamble_document()
    head = Element("heading", SectionAnchor((2,)), SectionAnchor((2,)), "Two", 1)
    after = Document("sections", (*before.elements, head))
    assert after.keys()[:-1] == before.keys()


def test_section_zero_after_a_heading_is_refused() -> None:
    late = Element("text", S0, None, "late")
    elements = preamble_document().elements
    for at in (3, 4):
        with pytest.raises(InvalidDocument, match=r"^text before the first heading must come"):
            Document("sections", (*elements[:at], late, *elements[at:]))


def test_a_heading_is_never_at_section_zero() -> None:
    with pytest.raises(InvalidDocument, match=r"^a heading cannot be before the first heading$"):
        Element("heading", S0, None, "H", 1)


@pytest.mark.parametrize(
    "anchor",
    [P1, SlideAnchor(1, False), S0, S1, LineAnchor(1, 1)],
    ids=["paged", "slides", "preamble", "sections", "lines"],
)
def test_no_element_has_section_zero_as_its_section(anchor: Any) -> None:
    with pytest.raises(InvalidDocument, match=r"^element section must name a heading$"):
        Element("text", anchor, S0, "t")


def test_document_field_rules() -> None:
    element = small_text()
    cases: list[Callable[[], object]] = [
        lambda: Document("unknown", ()),
        lambda: Document("paged", [element]),  # type: ignore[arg-type]
        lambda: Document("paged", (element,), [PartFailure(P1, "unreadable")]),  # type: ignore[arg-type]
        lambda: Document("paged", ("x",)),  # type: ignore[arg-type]
        lambda: Document("paged", (), ("x",)),  # type: ignore[arg-type]
        lambda: Document(Str("paged"), ()),
    ]
    for bad in cases:
        with pytest.raises(InvalidDocument):
            bad()
    for bad_reason in ("timeout", "", Str("unreadable"), "LEAK"):
        with pytest.raises(InvalidDocument):
            PartFailure(P1, bad_reason)
    with pytest.raises(InvalidDocument):
        PartFailure("page=1", "unreadable")  # type: ignore[arg-type]


def test_document_bounds_at_the_limit_and_one_past() -> None:
    many = tuple(small_text(1 + n % 1000) for n in range(MAX_ELEMENTS))
    document = Document("paged", many)
    assert len(document.keys()) == MAX_ELEMENTS
    with pytest.raises(DocumentTooLarge):
        Document("paged", (*many, small_text()))
    failures = tuple(PartFailure(P1, "unreadable") for _ in range(MAX_PART_FAILURES))
    Document("paged", (), failures)
    with pytest.raises(DocumentTooLarge):
        Document("paged", (), (*failures, failures[0]))


def test_total_characters_bound() -> None:
    block = "x" * MAX_ELEMENT_CHARS
    full = tuple(Element("text", P1, None, block) for _ in range(MAX_DOCUMENT_CHARS // len(block)))
    Document("paged", full)
    with pytest.raises(DocumentTooLarge):
        Document("paged", (*full, small_text()))
    # Cells count too.
    row = Element("table", P1, None, "", None, (("x" * MAX_ELEMENT_CHARS,),))
    with pytest.raises(DocumentTooLarge):
        Document("paged", (*full[:-1], row, row))


def test_too_large_is_an_invalid_document() -> None:
    assert issubclass(DocumentTooLarge, InvalidDocument)


def test_untrusted_is_always_true_and_not_a_field() -> None:
    document = sample_documents()["paged"]
    assert document.untrusted is True
    assert "untrusted" not in {f.name for f in dataclasses.fields(Document)}
    assert dataclasses.replace(document).untrusted is True
    with pytest.raises(TypeError):
        Document("paged", (), untrusted=False)  # type: ignore[call-arg]
    with pytest.raises((AttributeError, TypeError)):
        document.untrusted = False  # type: ignore[misc,assignment]


def test_keys_of_a_hand_built_document() -> None:
    document = Document(
        "paged",
        (
            small_text(1, "a"),
            small_text(1, "b"),
            small_text(2, "c"),
            Element("table", PageAnchor(1, 1), None, "t", None, (("x",),)),
            Element("text", PageAnchor(1, 2), None, "d"),
        ),
    )
    assert document.keys() == ("page=1#1", "page=1#2", "page=2#1", "page=1#3", "page=1-2#1")


def test_keys_of_sheets_and_slides() -> None:
    documents = sample_documents()
    assert documents["slides"].keys() == ("slide=1#1", "slide=1/notes#1", "slide=2#1")
    assert documents["sheets"].keys() == ("sheet=Sales%20Q1!A1:C2#1", "sheet=a%2Fb!B2#1")


def test_inserting_a_text_on_page_5_keeps_earlier_keys() -> None:
    elements = [small_text(p, f"e{p}{n}") for p in range(1, 7) for n in range(2)]
    before = Document("paged", tuple(elements))
    # Insert after the first element on page 5.
    at = next(i for i, e in enumerate(elements) if e.anchor == PageAnchor(5, 5)) + 1
    after = Document("paged", (*elements[:at], small_text(5, "new"), *elements[at:]))
    old, new = before.keys(), after.keys()
    assert new[:at] == old[:at]
    assert all(key in new for key in old[:at])
    # The elements on pages 1 to 4 keep their keys, wherever they are.
    assert new[: at - 1] == old[: at - 1]


def test_appending_keeps_earlier_keys_and_section_paths() -> None:
    documents = sample_documents()
    slides = documents["slides"]
    more = Element("text", SlideAnchor(9, False), None, "late")
    appended = Document("slides", (*slides.elements, more), slides.part_failures)
    assert appended.keys()[:-1] == slides.keys()
    sections = documents["sections"]
    head = Element("heading", SectionAnchor((2,)), SectionAnchor((2,)), "Two", 1)
    appended = Document("sections", (*sections.elements, head))
    assert appended.keys()[:-1] == sections.keys()
    assert appended.elements[:-1] == sections.elements


def test_keys_are_unique_in_every_sample_document() -> None:
    for document in sample_documents().values():
        keys = document.keys()
        assert len(set(keys)) == len(keys) == len(document.elements)
    # Same anchor kind, different anchor texts, never collide.
    mixed = Document("paged", (small_text(1), small_text(11), small_text(1), small_text(11)))
    assert mixed.keys() == ("page=1#1", "page=11#1", "page=1#2", "page=11#2")


def test_key_is_the_anchor_text_and_a_number() -> None:
    for document in sample_documents().values():
        for element, key in zip(document.elements, document.keys(), strict=True):
            assert key.startswith(anchor_text(element.anchor) + "#")


def test_failure_reasons() -> None:
    for reason in (
        "unsupported_media_type",
        "too_large",
        "encrypted",
        "corrupt",
        "timeout",
        "extractor_error",
        "invalid_output",
        "output_too_large",
    ):
        assert ExtractionFailure(reason).reason == reason
    for bad in ("", "unknown", Str("corrupt"), "corrupt: LEAK", None, 1):
        with pytest.raises(InvalidDocument):
            ExtractionFailure(bad)  # type: ignore[arg-type]


def test_result_with_a_document_and_with_a_failure() -> None:
    document = sample_documents()["paged"]
    ok = result_of(document)
    assert ok.ok is True
    assert ok.untrusted is True
    failed = result_of(ExtractionFailure("encrypted"))
    assert failed.ok is False
    assert failed.untrusted is True


def test_result_has_no_time_or_run_field() -> None:
    names = {f.name for f in dataclasses.fields(ExtractionResult)}
    assert names == {"content_hash", "media_type", "extractor", "extractor_version", "outcome"}
    assert result_of(ExtractionFailure("corrupt")) == result_of(ExtractionFailure("corrupt"))


@pytest.mark.parametrize(
    "args",
    [
        ("0" * 63, "a/b", "x", "1", ExtractionFailure("corrupt")),
        (HASH.upper(), "a/b", "x", "1", ExtractionFailure("corrupt")),
        (HASH + "\n", "a/b", "x", "1", ExtractionFailure("corrupt")),
        (HASH, "A/B", "x", "1", ExtractionFailure("corrupt")),
        (HASH, "a/b; charset=x", "x", "1", ExtractionFailure("corrupt")),
        (HASH, "a/b", "X", "1", ExtractionFailure("corrupt")),
        (HASH, "a/b", "x", "", ExtractionFailure("corrupt")),
        (HASH, "a/b", "x", "1", None),
        (HASH, "a/b", "x", "1", "failure"),
    ],
)
def test_result_field_rules(args: Any) -> None:
    with pytest.raises(InvalidDocument):
        ExtractionResult(*args)
