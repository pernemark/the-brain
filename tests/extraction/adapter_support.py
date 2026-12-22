"""Helpers for the adapter tests: run an adapter through the guard and list what it found.

All content is synthetic, written in the tests.
"""

from __future__ import annotations

from brain.extraction import (
    Document,
    ExtractionFailure,
    ExtractionRequest,
    ExtractionResult,
    Extractor,
    Extractors,
    PartFailure,
    anchor_text,
    encode,
    run,
    section_paths,
)

Row = tuple[str, str, int | None, tuple[int, ...] | None, str]


async def result_of(
    adapter: Extractor, content: bytes, media_type: str, *, timeout: float = 30
) -> ExtractionResult:
    [selected] = Extractors((adapter,)).candidates(media_type)
    request = ExtractionRequest(content, media_type)
    return await run(selected, request, max_bytes=len(content), timeout=timeout)


async def document_of(adapter: Extractor, content: bytes, media_type: str) -> Document:
    outcome = (await result_of(adapter, content, media_type)).outcome
    assert type(outcome) is Document, outcome
    assert outcome.layout == "lines"
    return outcome


async def reason_of(adapter: Extractor, content: bytes, media_type: str) -> str:
    outcome = (await result_of(adapter, content, media_type)).outcome
    assert type(outcome) is ExtractionFailure
    return outcome.reason


async def encoded(adapter: Extractor, content: bytes, media_type: str) -> bytes:
    return encode(await result_of(adapter, content, media_type))


def rows(document: Document) -> list[Row]:
    """(kind, anchor, level, section path, text) of each element."""
    return [
        (
            element.kind,
            anchor_text(element.anchor),
            element.level,
            None if element.section is None else element.section.path,
            element.text,
        )
        for element in document.elements
    ]


def texts(document: Document) -> list[str]:
    return [element.text for element in document.elements]


def lost(document: Document) -> list[tuple[str, str]]:
    failures: tuple[PartFailure, ...] = document.part_failures
    return [(anchor_text(failure.anchor), failure.reason) for failure in failures]


def check_sections(document: Document) -> None:
    """The heading sections equal ``section_paths`` of the heading levels."""
    headings = [e for e in document.elements if e.level is not None]
    paths = section_paths(tuple(e.level for e in headings if e.level is not None))
    assert [e.section.path for e in headings if e.section is not None] == list(paths)
