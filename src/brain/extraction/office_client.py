"""The ``docling`` adapter over the service for Office files (M07-16 decisions 4 and 5; I/O).

What it gives is what the child of ``docling_extractor`` reads in the service (``office_service``).
One ``POST {endpoint}/extract`` per extraction, the file as the body and the essence as its
``Content-Type``; no file name, no credential, no proxy and no redirect. The answer is something a
stranger wrote: it is read up to ``MAX_ENCODED_BYTES`` and checked by ``docling_wire``.

A service that is away, refuses, is busy or does not answer is ``ExtractorUnavailable``, which is
never turned into a record. A child that ended without an answer, and an answer that is cut off or
not in the form, are failures of that file. ``GET /healthz`` is asked first, with a short time-out,
so that a service that stands still is seen as away; while a healthy one reads a file, the guard's
time-out decides, as for a child of the worker. Logs carry a reason code and a status only.
"""

from __future__ import annotations

import logging

import httpx

import brain.core.h11_patterns  # noqa: F401
from brain.core.library_logs import quiet_library_logs
from brain.extraction import docling_wire as wire
from brain.extraction.docling_blocks_calc import NAME
from brain.extraction.document import Document
from brain.extraction.document_policy import MAX_ENCODED_BYTES
from brain.extraction.errors import ExtractionError, ExtractorUnavailable
from brain.extraction.extractor import ExtractionRequest
from brain.extraction.result import ExtractionFailure
from brain.extraction.slices import off_loop
from brain.extraction.tika_policy import is_encrypted_package

MAX_ANSWER_BYTES = MAX_ENCODED_BYTES
_HEALTH_SECONDS = 10.0
_CONNECT_SECONDS = 10.0
# Longer than the guard's time-out (300 s), which therefore decides.
_EXCHANGE_SECONDS = 360.0
_HEADERS = {"Accept-Encoding": "identity", "User-Agent": "brain-extraction"}

_log = logging.getLogger(__name__)


def _unavailable(reason: str, status: int | None = None) -> ExtractorUnavailable:
    _log.warning("office extractor unavailable: reason=%s status=%s", reason, status)
    return ExtractorUnavailable()


def _quiet_client_logs() -> None:
    """``httpx`` logs every request's URL at ``INFO``; keep the endpoint out of the logs."""
    quiet_library_logs()
    logger = logging.getLogger("httpx")
    if logger.level < logging.WARNING:
        logger.setLevel(logging.WARNING)


class OfficeServiceExtractor:
    """An :class:`~brain.extraction.extractor.Extractor` over one service for Office files."""

    name = NAME
    version = wire.VERSION
    family = "office"
    media_types = wire.MEDIA_TYPES

    def __init__(self, endpoint: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = endpoint.removesuffix("/")
        self._transport = transport
        _quiet_client_logs()

    def __repr__(self) -> str:
        return "<OfficeServiceExtractor>"

    async def extract(self, request: ExtractionRequest) -> Document | ExtractionFailure:
        if request.essence not in self.media_types:
            return ExtractionFailure("unsupported_media_type")
        if is_encrypted_package(request.essence, request.content):
            return ExtractionFailure("encrypted")
        if len(request.content) > wire.MAX_BODY_BYTES:
            return ExtractionFailure("too_large")
        answer = await self._ask(request)
        if answer is None:
            return ExtractionFailure("too_large")
        return await off_loop(wire.decode_answer, answer)

    def _client(self, seconds: float) -> httpx.AsyncClient:
        """A client of its own for each request, so nothing is left open between jobs."""
        return httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(seconds, connect=_CONNECT_SECONDS),
            transport=self._transport,
            headers=_HEADERS,
        )

    async def _check_health(self) -> None:
        try:
            async with (
                self._client(_HEALTH_SECONDS) as client,
                client.stream("GET", self._base + wire.HEALTH_PATH) as response,
            ):
                status = response.status_code
        except httpx.HTTPError:
            raise _unavailable("health") from None
        if status != 200:
            raise _unavailable("health", status)

    async def _ask(self, request: ExtractionRequest) -> bytes | None:
        """The service's answer, or ``None`` for a file or an answer over its bound."""
        await self._check_health()
        status: int | None = None
        try:
            async with (
                self._client(_EXCHANGE_SECONDS) as client,
                client.stream(
                    "POST",
                    self._base + wire.EXTRACT_PATH,
                    content=request.content,
                    headers={"Content-Type": request.essence},
                ) as response,
            ):
                status = response.status_code
                if status == 413:
                    return None
                if status == wire.CHILD_FAILED_STATUS:
                    raise ExtractionError("the Docling child failed")
                if status != 200:
                    raise _unavailable("status", status)
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ExtractionError("the answer is encoded")
                return await self._read(response)
        except httpx.HTTPError:
            if status == 200:
                raise ExtractionError("the answer was cut off") from None
            raise _unavailable("no_answer", status) from None

    async def _read(self, response: httpx.Response) -> bytes | None:
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_raw():
            size += len(chunk)
            if size > MAX_ANSWER_BYTES:
                return None
            chunks.append(chunk)
        return b"".join(chunks)
