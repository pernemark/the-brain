"""Builders for the extraction tests. All values are synthetic."""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from typing import cast

from brain.extraction import (
    Document,
    Element,
    ExtractionFailure,
    ExtractionRequest,
    ExtractionResult,
    Extractors,
    LineAnchor,
    PageAnchor,
    PartFailure,
    SectionAnchor,
    SelectedExtractor,
    SheetAnchor,
    SlideAnchor,
)

SYNTHETIC_MEDIA_TYPE = "text/x-brain-test"
HASH = hashlib.sha256(b"synthetic").hexdigest()


def heading(anchor: PageAnchor | SlideAnchor | SectionAnchor | LineAnchor, text: str) -> Element:
    return Element("heading", anchor, SectionAnchor((1,)), text, 1)


def text_element(anchor: PageAnchor | SlideAnchor | SectionAnchor | LineAnchor) -> Element:
    return Element("text", anchor, None, "some text")


def small_text(page: int = 1, text: str = "x") -> Element:
    return Element("text", PageAnchor(page, page), None, text)


def sample_documents() -> dict[str, Document]:
    """One synthetic document of every layout, with every element kind between them."""
    s1 = SectionAnchor((1,))
    s11 = SectionAnchor((1, 1))
    return {
        "paged": Document(
            "paged",
            (
                Element("heading", PageAnchor(1, 1), s1, "Title", 1),
                Element("text", PageAnchor(1, 1), s1, "Body  with  spaces \u00e5"),
                Element("table", PageAnchor(2, 3), s1, "", None, (("a", "b"), ("c",))),
                Element("text", PageAnchor(2, 3), s1, "More"),
            ),
            (PartFailure(PageAnchor(4, 4), "unreadable"),),
        ),
        "slides": Document(
            "slides",
            (
                Element("heading", SlideAnchor(1, False), s1, "Intro", 2),
                Element("notes", SlideAnchor(1, True), s1, "Say hello"),
                Element("table", SlideAnchor(2, False), s1, "cap", None, (("1",),)),
            ),
            (PartFailure(SlideAnchor(3, False), "ocr_unreadable"),),
        ),
        "sections": Document(
            "sections",
            (
                Element("heading", s1, s1, "One", 1),
                Element("text", s1, s1, "Alpha"),
                Element("heading", s11, s11, "One.One", 2),
                Element("text", s11, s11, "Beta"),
                Element("text", s11, s11, "Gamma"),
            ),
        ),
        "lines": Document(
            "lines",
            (
                Element("text", LineAnchor(1, 3), None, "def f():\n    pass"),
                Element("heading", LineAnchor(5, 5), s1, "# Heading", 1),
            ),
            (PartFailure(LineAnchor(9, 12), "too_large"),),
        ),
        "sheets": Document(
            "sheets",
            (
                Element("sheet", SheetAnchor("Sales Q1", 1, 1, 2, 3), None, "", None, (("a",), ())),
                Element("sheet", SheetAnchor("a/b", 2, 2, 2, 2), None, "t", None, (("x",),)),
            ),
            (PartFailure(SheetAnchor("Sales Q1", 10, 1, 20, 4), "unsupported"),),
        ),
        "empty": Document("paged", ()),
    }


def result_of(outcome: Document | ExtractionFailure) -> ExtractionResult:
    return ExtractionResult(HASH, SYNTHETIC_MEDIA_TYPE, "test", "1.0", outcome)


class Adapter:
    """A small adapter written in a test: ``behaviour`` runs in place of a real extraction."""

    name = "test"
    version = "1.0"
    family = "text"

    def __init__(
        self,
        behaviour: Callable[[ExtractionRequest], Awaitable[object]],
        media_types: frozenset[str] = frozenset({SYNTHETIC_MEDIA_TYPE}),
    ) -> None:
        self.behaviour = behaviour
        self.media_types = media_types
        self.calls = 0

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        self.calls += 1
        return cast(Document | ExtractionFailure, await self.behaviour(request))


def selected(adapter: Adapter) -> SelectedExtractor:
    (info,) = Extractors([adapter]).candidates(SYNTHETIC_MEDIA_TYPE)
    return info


def request(content: bytes = b"data", media_type: str = SYNTHETIC_MEDIA_TYPE) -> ExtractionRequest:
    return ExtractionRequest(content, media_type)
