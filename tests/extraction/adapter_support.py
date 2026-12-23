"""Helpers for the adapter tests: run an adapter through the guard and list what it found.

All content is synthetic, written in the tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator
from types import ModuleType

import pytest

from brain.extraction import (
    MAX_ELEMENTS,
    Document,
    Element,
    ExtractionFailure,
    ExtractionRequest,
    ExtractionResult,
    Extractor,
    Extractors,
    PageAnchor,
    PartFailure,
    anchor_text,
    encode,
    html_extractor,
    run,
    section_paths,
    slices,
    tika_xhtml,
)

Row = tuple[str, str, int | None, tuple[int, ...] | None, str]


class SliceClock:
    """A clock of the running loop's own for ``asyncio.timeout``: it moves only when a reader
    takes a slice, by one each time, so a time-out test does not depend on the machine's load.
    ``breathe`` is wrapped in every module that imports it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.slices = 0
        loop = asyncio.get_running_loop()
        start = loop.time()
        breathe = slices.breathe

        async def counted() -> None:
            self.slices += 1
            await breathe()

        monkeypatch.setattr(loop, "time", lambda: start + self.slices)
        for module in (slices, html_extractor, tika_xhtml):
            monkeypatch.setattr(module, "breathe", counted)


def bound_document() -> Document:
    """A document with exactly ``MAX_ELEMENTS`` elements."""
    element = Element("text", PageAnchor(1, 1), None, "word " * 20)
    return Document("paged", (element,) * MAX_ELEMENTS)


class Turns:
    """How often the event loop came round: a task that only yields counts them."""

    def __init__(self) -> None:
        self.count = 0

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(0)
            self.count += 1

    @contextlib.asynccontextmanager
    async def ticking(self) -> AsyncIterator[None]:
        ticker = asyncio.create_task(self._tick())
        try:
            yield
        finally:
            ticker.cancel()

    def during(self, monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str) -> list[int]:
        """Wrap ``module.name``; the list gets the turns taken while each call of it ran, so no
        await around the call can supply them. A call on the loop gets none."""
        real = getattr(module, name)
        taken: list[int] = []

        def counted(value: object) -> object:
            before = self.count
            made = real(value)
            taken.append(self.count - before)
            return made

        monkeypatch.setattr(module, name, counted)
        return taken


class Held:
    """``module.name`` waits in its thread until the test releases it. The wait is bounded, so a
    call on the loop fails the test instead of hanging it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str) -> None:
        self.started, self.release, self.ended = (threading.Event() for _ in range(3))
        real = getattr(module, name)

        def held(value: object) -> object:
            self.started.set()
            try:
                self.release.wait(10)
                return real(value)
            finally:
                self.ended.set()

        monkeypatch.setattr(module, name, held)

    async def cancel(self, task: asyncio.Task[object]) -> None:
        """Cancel ``task`` while the thread waits, require the bare ``CancelledError`` at once,
        then let the thread end."""
        try:
            async with asyncio.timeout(5):
                while not self.started.is_set():
                    await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError) as caught:
                await task
            assert type(caught.value) is asyncio.CancelledError
            assert not caught.value.args
            assert not self.ended.is_set()
        finally:
            self.release.set()
        assert await asyncio.to_thread(self.ended.wait, 10)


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
