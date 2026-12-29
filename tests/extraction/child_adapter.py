"""The ``docling`` adapter over a child of the test process: the harness under which the tests of
the parser's child run it, as the service does (``office_service``), without the service.

The platform has no such adapter (M07-17): its worker starts no child.
"""

from __future__ import annotations

import asyncio
import contextlib
from asyncio.subprocess import Process
from collections.abc import Iterator

import pytest

from brain.config import Settings
from brain.extraction import adapters
from brain.extraction import docling_extractor as parent
from brain.extraction import docling_wire as wire
from brain.extraction.document import Document
from brain.extraction.errors import ExtractionError
from brain.extraction.extractor import ExtractionRequest, Extractors
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import off_loop
from brain.extraction.tika_policy import is_encrypted_package

ENDPOINT = "http://office.invalid"  # never asked


async def _send(child: Process, content: bytes) -> None:
    assert child.stdin is not None
    try:
        child.stdin.write(content)
        await child.stdin.drain()
        child.stdin.close()
    except (BrokenPipeError, ConnectionResetError):
        pass  # the child ended first; its exit says how


class DoclingExtractor:
    """An :class:`~brain.extraction.extractor.Extractor` over Docling in a child process."""

    name = "docling"
    version = wire.VERSION
    family = "office"
    media_types = wire.MEDIA_TYPES

    def __init__(self, command: tuple[str, ...] = parent.CHILD_COMMAND) -> None:
        """``command`` starts the child; a test gives a script that changes it first."""
        self._command = command
        self._one = asyncio.Semaphore(1)

    def __repr__(self) -> str:
        return "<DoclingExtractor>"

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        if request.essence not in self.media_types:
            return ExtractionFailure("unsupported_media_type")
        if is_encrypted_package(request.essence, request.content):
            return ExtractionFailure("encrypted")
        async with self._one:
            answer = await self._run(request)
        if answer is None:
            return ExtractionFailure("too_large")
        return await off_loop(wire.decode_answer, answer)

    async def _run(self, request: ExtractionRequest) -> bytes | None:
        child = await parent.start_child(self._command, request.essence)
        sending = asyncio.ensure_future(_send(child, request.content))
        try:
            answer = await parent.receive_answer(child)
            if answer is None:
                return None
            if await child.wait() != 0:
                raise ExtractionError("the Docling child failed")
            return answer
        finally:
            sending.cancel()
            await parent.end_child(child)


@contextlib.contextmanager
def child_in_place_of_the_service() -> Iterator[None]:
    """The adapters built inside have the child where the client of the service would be. The
    settings still say whether there is one: give them :data:`ENDPOINT`."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adapters, "OfficeServiceExtractor", lambda endpoint: DoclingExtractor())
        yield


def production_extractors(settings: Settings) -> Extractors:
    """The adapters the worker extracts with where the service for Office files is set, with the
    child in the place of its client."""
    at = settings.model_copy(update={"office_extractor_endpoint": ENDPOINT})
    with child_in_place_of_the_service():
        return adapters.production_extractors(at)
