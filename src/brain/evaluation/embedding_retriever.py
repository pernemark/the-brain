"""An M11-1 retriever that ranks a set's documents by an embedder's vectors (M11-5).

Exact and deterministic: the score is the ``math.fsum`` of the products of two unit vectors
(cosine, M08-1 D-c), documents are ordered by score descending and then by link, and nothing is
approximate. It embeds only through ``brain.core.embeddings.embed``, never an adapter.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from brain.core.embeddings import (
    MAX_TEXTS_PER_CALL,
    Embedder,
    EmbeddingsError,
    EmbeddingsFailed,
    EmbeddingSpace,
    embed,
)
from brain.evaluation.embedding_set import Document, InvalidEmbeddingSet
from brain.evaluation.retriever import HIT_LIMIT, RetrievedHit
from brain.evaluation.tasks import Query

__all__ = ["EmbeddingRetriever", "EvaluationAborted", "SpaceChanged"]


class EvaluationAborted(Exception):
    """The documents could not be embedded; ``reason`` is one of M08-1's failure reasons."""

    def __init__(self, reason: str) -> None:
        super().__init__(str(EmbeddingsFailed(reason)))
        self.reason = reason


class SpaceChanged(Exception):
    """A query vector came from another model space than the document vectors."""


def _reason(error: EmbeddingsError) -> str:
    return error.reason if type(error) is EmbeddingsFailed else "adapter_error"


class EmbeddingRetriever:
    """Built by :meth:`prepare`: every document embedded once, with purpose ``"document"``."""

    def __init__(
        self,
        embedder: Embedder,
        space: EmbeddingSpace,
        links: tuple[str, ...],
        vectors: tuple[tuple[float, ...], ...],
        query_timeout: float,
    ) -> None:
        self._embedder = embedder
        self._space = space
        self._links = links
        self._vectors = vectors
        self._query_timeout = query_timeout

    @property
    def space(self) -> EmbeddingSpace:
        return self._space

    @classmethod
    async def prepare(
        cls,
        embedder: Embedder,
        documents: Sequence[Document],
        *,
        timeout: float = 300.0,
        query_timeout: float = 30.0,
    ) -> EmbeddingRetriever:
        if any(len(d.text) > embedder.max_text_chars for d in documents):
            raise InvalidEmbeddingSet("documents: a text is longer than the embedder accepts")
        texts = [d.text for d in documents]
        space: EmbeddingSpace | None = None
        vectors: list[tuple[float, ...]] = []
        reason: str | None = None
        try:
            for start in range(0, len(texts), MAX_TEXTS_PER_CALL):
                piece = texts[start : start + MAX_TEXTS_PER_CALL]
                batch = await embed(embedder, piece, "document", timeout=timeout)
                space = batch.space
                vectors.extend(batch.vectors)
        except EmbeddingsError as error:
            reason = _reason(error)
        if reason is not None:
            raise EvaluationAborted(reason) from None
        if space is None:
            raise InvalidEmbeddingSet("documents: there is no document to embed")
        links = tuple(d.link for d in documents)
        return cls(embedder, space, links, tuple(vectors), query_timeout)

    async def search(self, caller: str, query: Query, limit: int) -> Sequence[RetrievedHit]:
        del caller  # access is not measured here
        batch = await embed(self._embedder, (query.text,), "query", timeout=self._query_timeout)
        if batch.space != self._space:
            raise SpaceChanged
        (vector,) = batch.vectors
        scored = [
            (-math.fsum(a * b for a, b in zip(vector, other, strict=True)), link)
            for link, other in zip(self._links, self._vectors, strict=True)
        ]
        scored.sort()
        return [RetrievedHit(link) for _, link in scored[: min(limit, HIT_LIMIT)]]
