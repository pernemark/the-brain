"""The embeddings port and its guard (spec D7, ``docs/work/M08-1.md`` 2, 3).

An :class:`Embedder` turns texts into vectors for one :class:`EmbeddingSpace`. Platform code
embeds only through :func:`embed`, never by calling an adapter: the guard checks the input
before any call, splits it into batches, bounds the whole call with one time-out, checks every
vector, and returns it unit length (D-c) in a :class:`EmbeddingBatch` that names its space.
Every failure is :class:`EmbeddingsFailed` with fixed text, raised outside any ``except`` block.
A ``BaseException`` is decided by ``guard_exceptions.propagates`` after the time-out context
exited, as ``brain.core.identity`` does.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Protocol

from brain.core import embeddings_policy as policy
from brain.core import guard_exceptions
from brain.core.embeddings_errors import (
    FAILURE_REASONS,
    EmbeddingInputError,
    EmbeddingsConfigError,
    EmbeddingsError,
    EmbeddingsFailed,
    InvalidEmbeddingSpace,
)
from brain.core.embeddings_policy import MAX_DIMENSION, MAX_TEXTS_PER_CALL, PURPOSES
from brain.core.embeddings_space import EmbeddingSpace

__all__ = [
    "FAILURE_REASONS",
    "MAX_DIMENSION",
    "MAX_TEXTS_PER_CALL",
    "PURPOSES",
    "Embedder",
    "EmbeddingBatch",
    "EmbeddingInputError",
    "EmbeddingSpace",
    "EmbeddingsConfigError",
    "EmbeddingsError",
    "EmbeddingsFailed",
    "InvalidEmbeddingSpace",
    "embed",
]

_INPUT_REFUSED = "the texts to embed are not valid"


class Embedder(Protocol):
    """An adapter to an embedding service. Deployment supplies it; tests use a fake."""

    space: EmbeddingSpace
    max_batch: int
    max_text_chars: int

    async def embed_batch(
        self, texts: tuple[str, ...], purpose: str
    ) -> tuple[tuple[float, ...], ...]: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True, slots=True, repr=False)
class EmbeddingBatch:
    """Unit-length vectors in input order and the space that made them. Only :func:`embed`
    creates one. It holds no time and nothing that changes between runs on the same input."""

    space: EmbeddingSpace
    vectors: tuple[tuple[float, ...], ...]

    def __repr__(self) -> str:
        return f"<EmbeddingBatch {len(self.vectors)} vectors>"


def _decided(error: BaseException) -> str:
    """The reason an adapter's error maps to; re-raises what must propagate."""
    if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
        raise error
    if type(error) is EmbeddingsFailed:
        reason = error.reason
        if type(reason) is str and reason in FAILURE_REASONS:
            return reason
    return "adapter_error"


def _limits(embedder: Embedder) -> tuple[EmbeddingSpace, int, int]:
    reason = "adapter_error"
    try:
        space = embedder.space
        max_batch = embedder.max_batch
        max_chars = embedder.max_text_chars
        if (
            type(space) is EmbeddingSpace
            and type(max_batch) is int
            and 1 <= max_batch <= MAX_TEXTS_PER_CALL
            and type(max_chars) is int
            and 1 <= max_chars <= policy.MAX_TEXT_CHARS_LIMIT
        ):
            return (
                EmbeddingSpace(
                    space.model,
                    space.version,
                    space.dimension,
                    space.query_prefix,
                    space.document_prefix,
                ),
                max_batch,
                max_chars,
            )
    except BaseException as error:
        reason = _decided(error)
    raise EmbeddingsFailed(reason) from None


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False  # the error holds the text: it is dropped here, never raised or chained
    return True


def _checked_texts(texts: object, purpose: object, max_chars: int) -> tuple[str, ...]:
    if (type(texts) is not tuple and type(texts) is not list) or not (
        1 <= len(texts) <= MAX_TEXTS_PER_CALL
    ):
        raise EmbeddingInputError(_INPUT_REFUSED)
    if type(purpose) is not str or purpose not in PURPOSES:
        raise EmbeddingInputError(_INPUT_REFUSED)
    for text in texts:
        if type(text) is not str or not text.strip() or len(text) > max_chars:
            raise EmbeddingInputError(_INPUT_REFUSED)
        if not _encodable(text):
            raise EmbeddingInputError(_INPUT_REFUSED)
    return tuple(texts)


def _valid_vector(vector: object, dimension: int) -> tuple[float, ...] | None:
    if type(vector) is not tuple or len(vector) != dimension:
        return None
    if any(type(value) is not float or not math.isfinite(value) for value in vector):
        return None
    return policy.normalise(vector)


def _checked_answer(answer: object, count: int, dimension: int) -> list[tuple[float, ...]]:
    if type(answer) is not tuple or len(answer) != count:
        raise EmbeddingsFailed("invalid_response")
    vectors: list[tuple[float, ...]] = []
    for member in answer:
        vector = _valid_vector(member, dimension)
        if vector is None:
            raise EmbeddingsFailed("invalid_response")
        vectors.append(vector)
    return vectors


def _checked_timeout(timeout: object) -> float:
    if type(timeout) not in (int, float) or not (0 < float(timeout) < math.inf):  # type: ignore[arg-type]
        raise EmbeddingInputError(_INPUT_REFUSED)
    return float(timeout)  # type: ignore[arg-type]


async def embed(
    embedder: Embedder, texts: tuple[str, ...] | list[str], purpose: str, *, timeout: float
) -> EmbeddingBatch:
    """The unit-length vectors of ``texts``, in order. See the module text for the rules."""
    space, max_batch, max_chars = _limits(embedder)
    checked = _checked_texts(texts, purpose, max_chars)
    seconds = _checked_timeout(timeout)
    answers: list[tuple[int, object]] = []
    reason: str | None = None
    try:
        async with asyncio.timeout(seconds) as scope:
            for start in range(0, len(checked), max_batch):
                piece = checked[start : start + max_batch]
                answers.append((len(piece), await embedder.embed_batch(piece, purpose)))
        if scope.expired():  # the adapter swallowed the cancellation and answered late
            reason = "timeout"
    except BaseException as error:  # decided after the time-out context exited
        reason = "timeout" if scope.expired() else _decided(error)
    if reason is not None:
        raise EmbeddingsFailed(reason) from None
    vectors: list[tuple[float, ...]] = []
    for count, answer in answers:
        vectors.extend(_checked_answer(answer, count, space.dimension))
    return EmbeddingBatch(space, tuple(vectors))
