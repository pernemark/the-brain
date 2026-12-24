"""Values changed after construction are refused by ``encode`` (M07-12 criterion 3): the plain
form of a part is made as it is written, and only the parts of ``elements`` and ``part_failures``
are written so."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from brain.extraction import (
    Document,
    Element,
    ExtractionFailure,
    ExtractionResult,
    InvalidAnchor,
    InvalidDocument,
    PageAnchor,
    PartFailure,
    decode,
    encode,
)
from tests.extraction.support import result_of


def parts() -> tuple[ExtractionResult, Document, list[Element], PartFailure]:
    """Text, a heading, a table and a part failure."""
    elements = [
        Element("text", PageAnchor(1, 1), None, "a"),
        Element("heading", PageAnchor(1, 1), None, "H", 1),
        Element("table", PageAnchor(2, 2), None, "", rows=(("c", "d"),)),
    ]
    failure = PartFailure(PageAnchor(3, 3), "unreadable")
    document = Document("paged", tuple(elements), (failure,))
    return result_of(document), document, elements, failure


def change(target: object, name: str, value: object) -> None:
    object.__setattr__(target, name, value)


def refused(result: ExtractionResult) -> None:
    with pytest.raises(InvalidDocument) as error:
        encode(result)
    assert str(error.value) == "value cannot be encoded"
    assert error.value.__cause__ is None
    assert error.value.__context__ is None


# Every place that takes a value as it stands: (object, field). 0 is the text element, 1 the
# heading, "failure" the part failure.
PLACES: list[tuple[Any, str]] = [
    ("result", "content_hash"),
    ("result", "media_type"),
    ("result", "extractor"),
    ("result", "extractor_version"),
    ("document", "layout"),
    (0, "kind"),
    (0, "text"),
    (0, "level"),
    (1, "level"),
    ("failure", "reason"),
]
STRANGERS = ["element", "next element", "failure", "in a list", "in a mapping"]


@pytest.mark.parametrize("stranger", STRANGERS)
@pytest.mark.parametrize(("place", "name"), PLACES, ids=[f"{p}-{n}" for p, n in PLACES])
def test_a_part_that_stands_for_a_value_is_refused(place: Any, name: str, stranger: str) -> None:
    result, document, elements, failure = parts()
    spare = Element("text", PageAnchor(9, 9), None, "spare")
    # "next element" is the part that would be written next after the place itself.
    following = elements[place + 1] if isinstance(place, int) else elements[0]
    value: object = {
        "element": spare,
        "next element": following,
        "failure": failure,
        "in a list": [spare],
        "in a mapping": {"a": spare},
    }[stranger]
    targets = {"result": result, "document": document, "failure": failure}
    target = elements[place] if isinstance(place, int) else targets[place]
    if value is target:
        value = spare
    change(target, name, value)

    refused(result)


def test_parts_that_stand_for_each_others_text_are_refused() -> None:
    result, _, elements, _ = parts()
    change(elements[0], "text", elements[1])
    change(elements[1], "text", elements[2])
    refused(result)


def test_a_failure_outcome_takes_no_part() -> None:
    outcome = ExtractionFailure("corrupt")
    result = result_of(outcome)
    change(outcome, "reason", PartFailure(PageAnchor(1, 1), "unreadable"))
    refused(result)


@pytest.mark.parametrize("value", ["element", "failure"])
def test_a_part_as_a_cell_is_refused(value: str) -> None:
    result, _, elements, failure = parts()
    change(elements[2], "rows", (("c", elements[0] if value == "element" else failure),))
    refused(result)


def test_a_part_in_the_other_parts_place_is_refused() -> None:
    result, document, elements, failure = parts()
    change(document, "elements", (*elements, failure))
    refused(result)
    result, document, elements, failure = parts()
    change(document, "part_failures", (failure, elements[0]))
    refused(result)


def test_a_list_for_a_tuple_is_refused() -> None:
    result, document, elements, failure = parts()
    change(document, "elements", elements)
    refused(result)
    result, document, _, failure = parts()
    change(document, "part_failures", [failure])
    refused(result)
    for rows in ([("c", "d")], (["c", "d"],)):
        result, _, elements, _ = parts()
        change(elements[2], "rows", rows)
        refused(result)


class Tuple(tuple[Any, ...]):
    pass


class Text(str):
    pass


def test_a_subclass_of_a_tuple_or_a_cell_is_refused() -> None:
    result, document, elements, failure = parts()
    change(document, "elements", Tuple(elements))
    refused(result)
    result, document, _, failure = parts()
    change(document, "part_failures", Tuple((failure,)))
    refused(result)
    for rows in (Tuple((("c",),)), (Tuple(("c",)),), ((Text("c"),),)):
        result, _, elements, _ = parts()
        change(elements[2], "rows", rows)
        refused(result)


def subclassed(value: Any) -> Any:
    """``value`` as an instance of a subclass of its class, with the same fields."""
    cls = type(value)
    made: Any = object.__new__(type(f"Sub{cls.__name__}", (cls,), {}))
    for name in cls.__slots__:
        change(made, name, getattr(value, name))
    return made


def test_a_subclass_of_each_class_is_refused() -> None:
    result, _, _, _ = parts()
    refused(subclassed(result))
    result, document, _, _ = parts()
    change(result, "outcome", subclassed(document))
    refused(result)
    result, document, elements, failure = parts()
    change(document, "elements", (subclassed(elements[0]), *elements[1:]))
    refused(result)
    result, document, _, failure = parts()
    change(document, "part_failures", (subclassed(failure),))
    refused(result)
    result = result_of(ExtractionFailure("corrupt"))
    change(result, "outcome", subclassed(result.outcome))
    refused(result)


def test_a_subclass_of_an_anchor_is_refused() -> None:
    result, _, elements, _ = parts()
    change(elements[0], "anchor", subclassed(elements[0].anchor))
    with pytest.raises(InvalidAnchor):
        encode(result)


def test_the_same_part_twice_is_still_written_twice() -> None:
    element = Element("text", PageAnchor(1, 1), None, "a")
    failure = PartFailure(PageAnchor(1, 1), "unreadable")
    result = result_of(Document("paged", (element, element), (failure, failure)))
    assert decode(encode(result)) == result
    assert encode(copy.deepcopy(result)) == encode(result)
