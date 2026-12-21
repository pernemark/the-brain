"""M08-1 criterion 12: one contract, run through the guard against the fake and the HTTP adapter."""

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager

import pytest

from brain.core.embeddings import Embedder, EmbeddingInputError, embed
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.fake_embedder import FakeEmbedder
from tests.core.embeddings_support import http_embedder

pytestmark = pytest.mark.anyio

DIMENSION = 8


Counter = Callable[[], int]  # the number of calls the backend has received


@asynccontextmanager
async def fake() -> AsyncIterator[tuple[Embedder, Counter]]:
    embedder = FakeEmbedder(DIMENSION, max_batch=4)
    yield embedder, lambda: len(embedder.calls)
    await embedder.aclose()


@asynccontextmanager
async def http() -> AsyncIterator[tuple[Embedder, Counter]]:
    with EmbeddingsStandIn(DIMENSION) as stand_in:
        embedder = http_embedder(stand_in.url, dimension=DIMENSION, embeddings_batch_size=4)
        yield embedder, lambda: len(stand_in.requests)
        await embedder.aclose()


BACKENDS = {"fake": fake, "http": http}


@pytest.fixture(params=sorted(BACKENDS))
async def backend(request: pytest.FixtureRequest) -> AsyncIterator[tuple[Embedder, Counter]]:
    async with AsyncExitStack() as stack:
        yield await stack.enter_async_context(BACKENDS[request.param]())


TEXTS = tuple(f"text number {i} with word{i % 3}" for i in range(10))


async def test_order_is_kept_and_batches_are_split(backend: tuple[Embedder, Counter]) -> None:
    embedder, calls = backend
    batch = await embed(embedder, TEXTS, "document", timeout=10.0)
    assert len(batch.vectors) == len(TEXTS)
    assert calls() == 3  # 4, 4 and 2 texts
    for index, text in enumerate(TEXTS):
        single = await embed(embedder, (text,), "document", timeout=10.0)
        assert single.vectors[0] == pytest.approx(batch.vectors[index])


async def test_the_same_text_gives_the_same_vector(backend: tuple[Embedder, Counter]) -> None:
    embedder, _ = backend
    first = await embed(embedder, ("same text", "other"), "document", timeout=10.0)
    second = await embed(embedder, ("other", "same text"), "document", timeout=10.0)
    assert first.vectors[0] == second.vectors[1]
    assert first.vectors[1] == second.vectors[0]
    assert first.vectors[0] != first.vectors[1]


async def test_vectors_are_unit_length_and_match_the_space(
    backend: tuple[Embedder, Counter],
) -> None:
    embedder, _ = backend
    batch = await embed(embedder, TEXTS, "query", timeout=10.0)
    assert batch.space == embedder.space
    for vector in batch.vectors:
        assert len(vector) == batch.space.dimension == DIMENSION
        assert sum(v * v for v in vector) == pytest.approx(1.0, abs=1e-9)


async def test_an_input_refusal_makes_no_call(backend: tuple[Embedder, Counter]) -> None:
    embedder, calls = backend
    for texts in ((), ("",), ("a", " "), ("x" * 9000,)):
        with pytest.raises(EmbeddingInputError):
            await embed(embedder, texts, "document", timeout=10.0)
    with pytest.raises(EmbeddingInputError):
        await embed(embedder, ("a",), "other", timeout=10.0)
    assert calls() == 0


async def test_aclose_is_idempotent(backend: tuple[Embedder, Counter]) -> None:
    embedder, _ = backend
    await embedder.aclose()
    await embedder.aclose()
