"""M08-1 criterion 7: the HTTP adapter's response. One stand-in script for each case."""

import pytest

from brain.core.embeddings import EmbeddingsFailed
from brain.core.embeddings_wire import max_response_bytes
from brain.testing.embeddings_stand_in import EmbeddingsStandIn, Scripted
from tests.core.embeddings_support import (
    answer,
    bad_bodies,
    embed_texts,
    good,
    http_embedder,
)

pytestmark = pytest.mark.anyio


async def test_shuffled_indices_come_back_in_input_order() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(shuffle=True))
        stand_in.queue(Scripted())
        embedder = http_embedder(stand_in.url)
        shuffled = await embed_texts(embedder, ("one two", "three four"))
        plain = await embed_texts(embedder, ("one two", "three four"))
        await embedder.aclose()
    assert shuffled == plain
    assert shuffled.vectors[0] != shuffled.vectors[1]


async def test_the_index_decides_not_the_position() -> None:
    vectors = good()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=answer([vectors[1], vectors[0]], indices=[1, 0])))
        embedder = http_embedder(stand_in.url)
        batch = await embed_texts(embedder)
        await embedder.aclose()
    first = batch.vectors[0]
    assert first[0] < batch.vectors[1][0]  # vector 0 is the one with the smaller first value


@pytest.mark.parametrize("name", sorted(bad_bodies()))
async def test_a_bad_response_is_invalid_and_not_retried(name: str) -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(bad_bodies()[name])
        embedder = http_embedder(stand_in.url)
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder)
        await embedder.aclose()
        assert len(stand_in.requests) == 1
    assert info.value.reason == "invalid_response"
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


async def test_a_valid_answer_with_extra_keys_and_another_model_is_accepted() -> None:
    vectors = good()
    entries = [
        {"index": i, "embedding": v, **{f"k{n}": n for n in range(300)}}
        for i, v in enumerate(vectors)
    ]
    import json

    body = json.dumps({"data": entries, "model": "something-else", "usage": {"n": 1}}).encode()
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(
            Scripted(body=body, headers=(("Content-Type", "Application/JSON; charset=utf-8"),))
        )
        embedder = http_embedder(stand_in.url)
        batch = await embed_texts(embedder)
        await embedder.aclose()
    assert len(batch.vectors) == 2
    assert "something-else" not in repr(batch)


async def test_integers_in_a_vector_are_accepted_as_floats() -> None:
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=answer([[1, 2, 3, 4, 5, 6, 7, 8]] * 2)))
        embedder = http_embedder(stand_in.url)
        batch = await embed_texts(embedder)
        await embedder.aclose()
    assert len(batch.vectors[0]) == 8


async def test_a_body_one_byte_over_the_bound_without_content_length_is_refused() -> None:
    bound = max_response_bytes(1, 8)
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=b" " * (bound + 1), content_length=False))
        embedder = http_embedder(stand_in.url, embeddings_batch_size=1)
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder, ("a",))
        await embedder.aclose()
    assert info.value.reason == "invalid_response"
    assert embedder.bytes_read == bound + 1


async def test_a_huge_body_without_content_length_is_not_read_to_the_end() -> None:
    bound = max_response_bytes(1, 8)
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=b" " * (50 * 1024 * 1024), content_length=False))
        embedder = http_embedder(stand_in.url, embeddings_batch_size=1)
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder, ("a",))
        await embedder.aclose()
    assert info.value.reason == "invalid_response"
    assert bound < embedder.bytes_read <= bound + 2 * 65536


async def test_a_body_exactly_at_the_bound_is_read() -> None:
    bound = max_response_bytes(1, 8)
    body = answer([[1.0] * 8])
    padded = body[:-1] + b" " * (bound - len(body)) + body[-1:]
    assert len(padded) == bound
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=padded, content_length=False))
        embedder = http_embedder(stand_in.url, embeddings_batch_size=1)
        batch = await embed_texts(embedder, ("a",))
        await embedder.aclose()
    assert len(batch.vectors) == 1
    assert embedder.bytes_read == bound


async def test_a_content_length_over_the_bound_is_refused_before_the_body_is_read() -> None:
    bound = max_response_bytes(1, 8)
    with EmbeddingsStandIn(8) as stand_in:
        stand_in.queue(Scripted(body=b" " * (bound + 1)))
        embedder = http_embedder(stand_in.url, embeddings_batch_size=1)
        with pytest.raises(EmbeddingsFailed) as info:
            await embed_texts(embedder, ("a",))
        await embedder.aclose()
    assert info.value.reason == "invalid_response"
    assert embedder.bytes_read == 0
