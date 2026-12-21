"""Helpers for the embeddings tests. Synthetic only: the texts and names here are made up."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from brain.config import Settings
from brain.core.embeddings import EmbeddingBatch, embed
from brain.core.http_embedder import HttpEmbedder
from brain.testing.embeddings_stand_in import Scripted


class Sleeps:
    """A recording ``sleep``: no test waits."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


def settings_for(url: str, *, dimension: int = 8, **extra: Any) -> Settings:
    return Settings(
        embeddings_endpoint=url,
        embeddings_model="test-model",
        embeddings_model_version="1",
        embeddings_dimension=dimension,
        **extra,
    )


def http_embedder(
    url: str, *, dimension: int = 8, sleeps: Sleeps | None = None, **extra: Any
) -> HttpEmbedder:
    return HttpEmbedder(
        settings_for(url, dimension=dimension, **extra),
        sleep=sleeps if sleeps is not None else Sleeps(),
    )


def secret_dir(root: Path, name: str, value: str) -> Path:
    directory = root / "secrets"
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(value + "\n", encoding="utf-8")
    return directory


async def embed_texts(
    embedder: HttpEmbedder,
    texts: tuple[str, ...] = ("alpha", "beta"),
    purpose: str = "document",
    timeout: float = 10.0,
) -> EmbeddingBatch:
    return await embed(embedder, texts, purpose, timeout=timeout)


def answer(
    vectors: Sequence[object], *, indices: list[object] | None = None, **extra: Any
) -> bytes:
    """A response body in the wire shape; ``indices`` and ``extra`` let a test bend it."""
    positions = list(range(len(vectors))) if indices is None else indices
    data = [{"index": i, "embedding": v} for i, v in zip(positions, vectors, strict=True)]
    return json.dumps({"data": data, **extra}).encode()


def good(count: int = 2, dimension: int = 8) -> list[list[float]]:
    return [[float(i + 1)] + [0.5] * (dimension - 1) for i in range(count)]


def bad_bodies() -> dict[str, Scripted]:
    """Responses that are all ``invalid_response`` for a two-text call of dimension 8."""
    vectors = good()
    short = [vectors[0], vectors[1][:-1]]
    return {
        "missing index": Scripted(body=answer(vectors, indices=[0, 2])),
        "duplicate index": Scripted(body=answer(vectors, indices=[1, 1])),
        "true as an index": Scripted(body=answer(vectors, indices=[True, 1])),
        "float index": Scripted(body=answer(vectors, indices=[0.0, 1])),
        "negative index": Scripted(body=answer(vectors, indices=[-1, 0])),
        "vector too short": Scripted(body=answer(short)),
        "vector too long": Scripted(body=answer([vectors[0], [*vectors[1], 1.0]])),
        "string in a vector": Scripted(body=answer([vectors[0], ["x", *vectors[1][1:]]])),
        "bool in a vector": Scripted(body=answer([vectors[0], [True, *vectors[1][1:]]])),
        "null in a vector": Scripted(body=answer([vectors[0], [None, *vectors[1][1:]]])),
        "NaN in the body": Scripted(body=answer(vectors).replace(b"0.5", b"NaN", 1)),
        "Infinity in the body": Scripted(body=answer(vectors).replace(b"0.5", b"Infinity", 1)),
        "1e999 in a vector": Scripted(body=answer(vectors).replace(b"0.5", b"1e999", 1)),
        "huge int in a vector": Scripted(
            body=answer(vectors).replace(b"0.5", b"1" + b"0" * 400, 1)
        ),
        "duplicate data key": Scripted(body=b'{"data":[],"data":[]}'),
        "not an object": Scripted(body=b"[1,2]"),
        "no data": Scripted(body=b"{}"),
        "too few entries": Scripted(body=answer(vectors[:1])),
        "too many entries": Scripted(body=answer([*vectors, vectors[0]])),
        "entry not an object": Scripted(body=b'{"data":[1,2]}'),
        "not json": Scripted(body=b"not json"),
        "not utf-8": Scripted(body=b'{"data":"\xff"}'),
        "html": Scripted(headers=(("Content-Type", "text/html"),), body=answer(vectors)),
        "no content type": Scripted(headers=(("Content-Type", ""),), body=answer(vectors)),
        "deeply nested": Scripted(body=b"[" * 100_000),
        "encoded body": Scripted(headers=(("Content-Encoding", "gzip"),), body=answer(vectors)),
    }
