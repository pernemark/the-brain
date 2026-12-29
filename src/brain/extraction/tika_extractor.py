"""The ``tika`` adapter: the fallback extractor, over the stack's Tika server (M07-4, M07-6; I/O).

One ``PUT {endpoint}/tika/xml`` per extraction of a document, the content as the body and the
essence as its ``Content-Type``. No file name, no ``X-Tika-*`` header, no fetch URL, no
credential, no proxy and no redirect. The XHTML of the answer is read by ``tika_xhtml``; what each
other answer means is
``tika_policy``. A failure of the service raises ``ExtractorUnavailable``, which is never turned
into a record; a failure the content causes is a failure reason or ``ExtractionError``. A record
names the Tika version, so ``GET /version`` must answer exactly that before anything is extracted
(rechecked at most once a minute). Logs carry a reason code and a status only.

OCR has a route of its own (M07-6), the preset ``ocr``, and only two requests use it: a PDF with a
page of next to no text is asked a second time, and a PNG or JPEG goes to it alone. The size of an
image is read from its header, here without decoding it: one that is too small or too large is not
given to the engine. A failed OCR of a PDF never costs the text of the ordinary route.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

import brain.core.h11_patterns  # noqa: F401
from brain.core.library_logs import quiet_library_logs
from brain.extraction import tika_policy as policy
from brain.extraction.anchors import PageAnchor
from brain.extraction.document import Document, PartFailure
from brain.extraction.errors import ExtractionError, ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.image_header_calc import image_header
from brain.extraction.ocr_pages_calc import pages_needing_ocr
from brain.extraction.result import ExtractionFailure
from brain.extraction.tika_blocks_calc import Reader
from brain.extraction.tika_xhtml import document_of, image_document, parse_xhtml

MAX_TIKA_RESPONSE_BYTES = 96 * 1024 * 1024
MAX_ERROR_BODY_BYTES = 64 * 1024
VERSION_CHECK_SECONDS = 60.0
_CONNECT_TIMEOUT_SECONDS = 10.0
# Longer than the guard's time-out (300 s), which therefore decides.
_EXCHANGE_TIMEOUT_SECONDS = 360.0
_HEADERS = {"Accept-Encoding": "identity", "User-Agent": "brain-extraction"}
_NOT_SENT = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.WriteError,
    httpx.WriteTimeout,
)

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _Answer:
    """One exchange: the status (``None``: no complete answer), its body, whether the body passed
    its bound, and whether the request never reached the server."""

    status: int | None
    body: bytes = b""
    over_bound: bool = False
    not_sent: bool = False


def _quiet_client_logs() -> None:
    """``httpx`` logs every request's URL at ``INFO``; keep the endpoint out of the logs."""
    quiet_library_logs()
    logger = logging.getLogger("httpx")
    if logger.level < logging.WARNING:
        logger.setLevel(logging.WARNING)


def _without_text(reason: str) -> Document:
    """An image of which nothing was read: one page, no element, and why."""
    return Document("paged", (), (PartFailure(PageAnchor(1, 1), reason),))


def _unavailable(reason: str, status: int | None = None) -> ExtractorUnavailable:
    _log.warning("tika unavailable: reason=%s status=%s", reason, status)
    return ExtractorUnavailable()


class TikaExtractor:
    """An :class:`~brain.extraction.extractor.Extractor` over one Tika server."""

    name = policy.NAME
    version = policy.VERSION
    family = "generic"
    media_types = policy.MEDIA_TYPES

    def __init__(
        self,
        endpoint: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base = endpoint.removesuffix("/")
        self._transport = transport
        self._clock = clock
        self._checked: float | None = None
        _quiet_client_logs()

    def __repr__(self) -> str:
        return "<TikaExtractor>"

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        if policy.is_encrypted_package(request.essence, request.content):
            return ExtractionFailure("encrypted")
        if request.essence in policy.IMAGES:
            return await self._image(request.content)
        await self._check_version()
        started = self._clock()
        answer = await self._put("/tika/xml", request.content, request.essence)
        if answer.status != 200:
            return await self._failed(answer)
        if answer.over_bound:
            return ExtractionFailure("too_large")
        reader = await parse_xhtml(answer.body, request.essence)
        ocr: Reader | None = None
        if (
            request.essence == "application/pdf"
            and pages_needing_ocr(reader)
            and self._clock() - started < policy.OCR_ONLY_AFTER_SECONDS
        ):
            found = await self._ocr(request.content, request.essence)
            ocr = found if isinstance(found, Reader) else None
        return await document_of(reader, ocr)

    async def _image(self, content: bytes) -> Document | ExtractionFailure:
        header = image_header(content)
        if header is None:
            return ExtractionFailure("corrupt")
        width, height = header.width, header.height
        if max(width, height) > policy.MAX_IMAGE_SIDE or width * height > policy.MAX_IMAGE_PIXELS:
            return _without_text("ocr_unreadable")
        if width < policy.MIN_IMAGE_WIDTH or height < policy.MIN_IMAGE_HEIGHT:
            return _without_text("no_text")
        await self._check_version()
        found = await self._ocr(content, header.essence)
        if isinstance(found, Reader):
            return await image_document(found)
        return found or _without_text("ocr_unreadable")

    async def _ocr(self, content: bytes, essence: str) -> Reader | ExtractionFailure | None:
        """What the OCR preset read; the failure when it refused the content; ``None`` when it did
        not read it (a time-out, or an error that belongs to the content). A service that cannot
        be used raises, as for any other request."""
        started = self._clock()
        try:
            async with asyncio.timeout(policy.OCR_EXCHANGE_SECONDS):
                answer = await self._put(policy.OCR_PATH, content, essence)
        except TimeoutError:
            answer = _Answer(None)
        try:
            if answer.status == 200:
                return None if answer.over_bound else await parse_xhtml(answer.body, essence)
            failure = await self._failed(answer)
        except ExtractorUnavailable:
            raise
        except Exception:
            _log.warning("tika ocr failed on content: status=%s", answer.status)
            return None
        # Tika answers 422 for a task time-out too: only an early one refuses the content.
        timed_out = self._clock() - started >= policy.OCR_TIMEOUT_SECONDS
        refused = policy.refusal_reason(answer.status or 0) is not None and not timed_out
        return failure if refused else None

    async def _put(self, path: str, content: bytes, essence: str) -> _Answer:
        return await self._exchange(
            "PUT",
            path,
            MAX_TIKA_RESPONSE_BYTES,
            content=content,
            headers={"Content-Type": essence, "Accept": "text/xml"},
        )

    async def _failed(self, answer: _Answer) -> ExtractionFailure:
        status = answer.status
        if status is None:
            if answer.not_sent:
                raise _unavailable("connect")
            return await self._blame("no_answer", status)
        reason = policy.refusal_reason(status)
        if reason is not None:
            return ExtractionFailure(reason)
        if status == 503:
            said = None if answer.over_bound else policy.unavailable_503(answer.body)
            if said == "too_large":
                return ExtractionFailure("too_large")
            if said == "crash":
                raise ExtractionError("the content crashed the Tika parser")
            raise _unavailable("busy", status)
        if policy.is_outage(status):
            raise _unavailable("server", status)
        return await self._blame("status", status)

    async def _blame(self, reason: str, status: int | None) -> ExtractionFailure:
        """An unexplained answer: a healthy server means the content caused it (an
        ``ExtractionError``, recorded ``extractor_error``), else the service is out."""
        self._checked = None
        await self._check_version()
        _log.warning("tika failed on content: reason=%s status=%s", reason, status)
        raise ExtractionError("Tika failed on this content")

    async def _check_version(self) -> None:
        now = self._clock()
        if self._checked is not None and now - self._checked < VERSION_CHECK_SECONDS:
            return
        answer = await self._exchange("GET", "/version", MAX_ERROR_BODY_BYTES)
        if answer.status != 200 or answer.over_bound or answer.body != policy.VERSION_BODY:
            self._checked = None
            raise _unavailable("version", answer.status)
        self._checked = now

    async def _exchange(
        self,
        method: str,
        path: str,
        limit: int,
        *,
        content: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> _Answer:
        """One request. A client of its own, so nothing is left open between jobs."""
        timeout = httpx.Timeout(_EXCHANGE_TIMEOUT_SECONDS, connect=_CONNECT_TIMEOUT_SECONDS)
        upload_failed = False

        async def trace(event: str, info: object) -> None:
            # ``httpcore`` swallows a failed upload and fails later, reading the answer.
            nonlocal upload_failed
            if event.endswith((".send_request_headers.failed", ".send_request_body.failed")):
                upload_failed = True

        try:
            async with (
                httpx.AsyncClient(
                    trust_env=False,
                    follow_redirects=False,
                    timeout=timeout,
                    transport=self._transport,
                ) as client,
                client.stream(
                    method,
                    self._base + path,
                    content=content,
                    headers={**_HEADERS, **(headers or {})},
                    extensions={"trace": trace},
                ) as response,
            ):
                return await self._read(response, limit)
        except _NOT_SENT:
            return _Answer(None, not_sent=True)
        except httpx.HTTPError:
            return _Answer(None, not_sent=upload_failed)

    async def _read(self, response: httpx.Response, limit: int) -> _Answer:
        status = response.status_code
        if status not in (200, 503):
            return _Answer(status)
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise _unavailable("encoding", status)
        limit = limit if status == 200 else MAX_ERROR_BODY_BYTES
        chunks: list[bytes] = []
        size = 0
        try:
            async for chunk in response.aiter_raw():
                size += len(chunk)
                if size > limit:
                    return _Answer(status, over_bound=True)
                chunks.append(chunk)
        except httpx.HTTPError:
            # A truncated 503 is a body that cannot be read; a truncated 200 is no answer.
            return _Answer(status if status == 503 else None)
        return _Answer(status, b"".join(chunks))
