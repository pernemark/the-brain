"""A fake Tika server over ``httpx.MockTransport``: it answers ``GET /version`` and
``PUT /tika/xml`` with what a test sets, and counts the requests. Synthetic only."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx

from brain.extraction import tika_policy
from brain.extraction.document import Document
from brain.extraction.tika_blocks_calc import Reader
from brain.extraction.tika_extractor import TikaExtractor
from brain.extraction.tika_xhtml import document_of, parse_xhtml

ENDPOINT = "http://127.0.0.1:9/tika-canary"
RECORDED = Path(__file__).parent / "fixtures" / "tika"


def recorded(name: str) -> bytes:
    return (RECORDED / f"{name}.xhtml").read_bytes()


def xhtml(body: str, head: str = "") -> bytes:
    return (
        f'<html xmlns="http://www.w3.org/1999/xhtml"><head>{head}</head><body>{body}</body></html>'
    ).encode()


async def read_xhtml(body: bytes, essence: str) -> Document:
    """The document of one answer of the ordinary route, with an OCR preset that read every page
    and found nothing: a page without text is then ``no_text``."""
    reader = await parse_xhtml(body, essence)
    ocr = Reader("paged")
    ocr.ocr_pages.update(range(1, reader.pages + 1))
    return await document_of(reader, ocr)


class Chunks(httpx.AsyncByteStream):
    """A body given in chunks, counting how many were read; ``breaks`` ends it with an error."""

    def __init__(self, chunks: list[bytes], *, breaks: bool = False) -> None:
        self.chunks = chunks
        self.breaks = breaks
        self.read = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.read += 1
            yield chunk
        if self.breaks:
            raise httpx.RemoteProtocolError("truncated answer")


class FakeTika:
    def __init__(self) -> None:
        self.version: bytes | Exception = tika_policy.VERSION_BODY
        self.status = 200
        self.body = xhtml("<p>Fake words.</p>")
        self.headers: dict[str, str] = {}
        self.stream: Chunks | None = None
        self.fails: Exception | None = None
        self.requests: list[httpx.Request] = []
        self.now = 0.0
        # The OCR preset (M07-6), and how long the ordinary request takes by the fake's clock.
        self.ocr_status = 200
        self.ocr_body = xhtml("")
        self.ocr_fails: Exception | None = None
        self.ocr_takes = 0.0
        self.takes = 0.0

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.method == "GET":
            if isinstance(self.version, Exception):
                raise self.version
            return httpx.Response(200, stream=Chunks([self.version]))
        if request.url.path.endswith(tika_policy.OCR_PATH):
            self.now += self.ocr_takes
            if self.ocr_fails is not None:
                raise self.ocr_fails
            return httpx.Response(self.ocr_status, stream=Chunks([self.ocr_body]))
        self.now += self.takes
        if self.fails is not None:
            raise self.fails
        stream = self.stream or Chunks([self.body])
        return httpx.Response(self.status, headers=self.headers, stream=stream)

    def adapter(self) -> TikaExtractor:
        return TikaExtractor(
            ENDPOINT, transport=httpx.MockTransport(self.handle), clock=lambda: self.now
        )

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests if r.method == "PUT"]

    def puts(self) -> int:
        return sum(request.method == "PUT" for request in self.requests)
