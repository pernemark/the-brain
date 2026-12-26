"""The HTTP adapter to the embedding service (spec D7, ``docs/work/M08-1.md`` 5 to 9, 15).

The only module that talks to an embedding service. It sends the text it is given to the one
operator-configured endpoint and nowhere else, caches nothing, and logs nothing but a reason
code, an attempt number and a status. The optional credential is a secret file read once.
No message, ``repr`` or log line holds a text, a prefix, a credential or its name, the endpoint,
a response body or reason phrase, a header or any exception's text. Every failure is
:class:`EmbeddingsFailed` with a fixed reason, raised outside any ``except`` block.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx

import brain.core.h11_patterns  # noqa: F401
from brain import __version__
from brain.config import Settings
from brain.core import embeddings_policy as policy
from brain.core import embeddings_wire as wire
from brain.core.connector_errors import SecretUnavailable
from brain.core.embeddings import EmbeddingBatch, embed
from brain.core.embeddings_errors import (
    EmbeddingInputError,
    EmbeddingsConfigError,
    EmbeddingsFailed,
    InvalidEmbeddingSpace,
)
from brain.core.embeddings_space import EmbeddingSpace
from brain.core.fetch_header_policy import value_ok
from brain.core.secret_refs import settings_secret

_log = logging.getLogger(__name__)
_QUIET_LOGGERS = ("httpx", "httpcore")
_QUIET_PREFIXES = ("httpx.", "httpcore.")
_RETRIED = frozenset({"unavailable", "timeout", "rate_limited"})
_CONNECT_TIMEOUT_SECONDS = 5.0
_REFUSED = "the texts to embed are not valid"
READINESS_TEXT = "readiness"
READINESS_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class _Outcome:
    """One attempt: ``reason`` None means a ``2xx`` answer whose body is ``body``."""

    reason: str | None
    status: int | None = None
    retry_after: str | None = None
    body: bytes = b""


def _quiet_client_logs() -> None:
    """Keep the client library's debug output (request headers) out of the logs."""
    known = [n for n in list(logging.root.manager.loggerDict) if n.startswith(_QUIET_PREFIXES)]
    for name in (*_QUIET_LOGGERS, *known):
        logger = logging.getLogger(name)
        if logger.level == logging.NOTSET or logger.level < logging.WARNING:
            logger.setLevel(logging.WARNING)


def _space_of(settings: Settings) -> EmbeddingSpace:
    space: EmbeddingSpace | None = None
    with contextlib.suppress(InvalidEmbeddingSpace):
        space = EmbeddingSpace(
            settings.embeddings_model or "",
            settings.embeddings_model_version or "",
            settings.embeddings_dimension or 0,
            settings.embeddings_query_prefix,
            settings.embeddings_document_prefix,
        )
    if space is None:  # raised here, outside the handler: the cause is not even the context
        raise EmbeddingsConfigError("the embeddings settings are not usable")
    return space


def _bearer(settings: Settings) -> str | None:
    name = settings.embeddings_credential_ref
    if name is None:
        return None
    value = ""
    with contextlib.suppress(SecretUnavailable):
        value = settings_secret(settings, name).reveal()
    if not value or not value_ok(value):
        raise EmbeddingsConfigError("the embeddings credential is unavailable")
    return f"Bearer {value}"


class HttpEmbedder:
    """An :class:`brain.core.embeddings.Embedder` over the one interface of ``embeddings_wire``."""

    def __init__(
        self,
        settings: Settings,
        *,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        if settings.embeddings_endpoint is None:
            raise EmbeddingsConfigError("the embeddings settings are not usable")
        self.space = _space_of(settings)
        self.max_batch = settings.embeddings_batch_size
        self.max_text_chars = settings.embeddings_max_text_chars
        self.bytes_read = 0  # of the last response body, for tests of the size bound
        self._url = wire.request_url(settings.embeddings_endpoint)
        self._timeout = settings.embeddings_timeout_seconds
        self._attempts = settings.embeddings_max_attempts
        self._sleep = sleep
        self._max_request = wire.max_request_bytes(self.max_batch, self.max_text_chars)
        self._max_response = wire.max_response_bytes(self.max_batch, self.space.dimension)
        headers = {
            "Content-Type": wire.CONTENT_TYPE,
            "Accept": wire.CONTENT_TYPE,
            "Accept-Encoding": "identity",
            "User-Agent": f"brain-embeddings/{__version__}",
        }
        bearer = _bearer(settings)
        if bearer is not None:
            headers["Authorization"] = bearer
        _quiet_client_logs()
        self._client = httpx.AsyncClient(
            headers=headers,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(
                self._timeout, connect=min(_CONNECT_TIMEOUT_SECONDS, self._timeout)
            ),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
        )

    def __repr__(self) -> str:
        return "<HttpEmbedder>"

    async def aclose(self) -> None:
        await self._client.aclose()

    def _request_body(self, texts: tuple[str, ...], purpose: str) -> bytes:
        if (
            type(texts) is not tuple
            or not 1 <= len(texts) <= self.max_batch
            or purpose not in policy.PURPOSES
            or any(type(text) is not str or len(text) > self.max_text_chars for text in texts)
        ):
            raise EmbeddingInputError(_REFUSED)
        body = wire.build_body(self.space.model, self.space.prefix_for(purpose), texts)
        if len(body) > self._max_request:
            raise EmbeddingInputError(_REFUSED)
        return body

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]:
        body = self._request_body(texts, purpose)
        outcome = _Outcome("adapter_error")
        for attempt in range(1, self._attempts + 1):
            outcome = await self._once(body, len(texts))
            if outcome.reason is None:
                try:
                    return wire.parse_response(outcome.body, len(texts), self.space.dimension)
                except EmbeddingsFailed:
                    outcome = _Outcome("invalid_response", outcome.status)
            final = attempt == self._attempts or outcome.reason not in _RETRIED
            self._log_failure(outcome, attempt, final)
            if final:
                break
            await self._sleep(policy.retry_delay(attempt, outcome.status, outcome.retry_after))
        raise EmbeddingsFailed(outcome.reason or "adapter_error")

    def _log_failure(self, outcome: _Outcome, attempt: int, final: bool) -> None:
        _log.log(
            logging.WARNING if final else logging.INFO,
            "embeddings attempt failed",
            extra={
                "fields": {"reason": outcome.reason, "attempt": attempt, "status": outcome.status}
            },
        )

    async def _once(self, body: bytes, count: int) -> _Outcome:
        """One request and the whole body read, within one time-out. Never raises."""
        try:
            async with asyncio.timeout(self._timeout):
                async with self._client.stream("POST", self._url, content=body) as response:
                    outcome = await self._read(response, count)
        except (TimeoutError, httpx.TimeoutException):
            return _Outcome("timeout")
        except httpx.TransportError:
            return _Outcome("unavailable")
        except Exception:
            return _Outcome("adapter_error")
        return outcome

    async def _read(self, response: httpx.Response, count: int) -> _Outcome:
        status = response.status_code
        headers = response.headers
        if not 200 <= status < 300:
            return _Outcome(policy.reason_for_status(status), status, headers.get("retry-after"))
        invalid = _Outcome("invalid_response", status)
        length = headers.get("content-length")
        if (
            not wire.media_type_ok(headers.get("content-type"))
            or headers.get("content-encoding", "identity").lower() != "identity"
            or (length is not None and (not length.isdecimal() or int(length) > self._max_response))
        ):
            return invalid
        self.bytes_read = 0
        parts: list[bytes] = []
        async for chunk in response.aiter_raw():
            self.bytes_read += len(chunk)
            if self.bytes_read > self._max_response:
                return invalid
            parts.append(chunk)
        return _Outcome(None, status, None, b"".join(parts))


def embeddings_check(settings: Settings) -> Callable[[], Awaitable[bool]]:
    """A readiness check: one short-lived adapter, one attempt, one probe text as a document."""

    async def check() -> bool:
        embedder = HttpEmbedder(settings.model_copy(update={"embeddings_max_attempts": 1}))
        try:
            batch: EmbeddingBatch = await embed(
                embedder, (READINESS_TEXT,), "document", timeout=READINESS_TIMEOUT_SECONDS
            )
        finally:
            await embedder.aclose()
        return len(batch.vectors) == 1 and len(batch.vectors[0]) == embedder.space.dimension

    return check
