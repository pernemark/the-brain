"""M08-1 criterion 10: the deterministic fake. Texts are synthetic and written here."""

import asyncio
import math
import os
import subprocess
import sys

import pytest

from brain.core.embeddings import EmbeddingsFailed, embed
from brain.testing.fake_embedder import FakeEmbedder, lexical_vector

pytestmark = pytest.mark.anyio


async def vectors(*texts: str, dimension: int = 64) -> tuple[tuple[float, ...], ...]:
    batch = await embed(FakeEmbedder(dimension), texts, "document", timeout=2.0)
    return batch.vectors


def cosine(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_same_text_same_vector_across_calls() -> None:
    assert await vectors("alpha beta") == await vectors("alpha beta")


def test_same_vector_across_hash_seeds() -> None:
    code = (
        "from brain.testing.fake_embedder import lexical_vector as f;"
        "print(f('alpha beta r\u00e4ksm\u00f6rg\u00e5s', 64))"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "random")
    }
    assert len(outputs) == 1


@pytest.mark.parametrize("dimension", [1, 2, 64, 4096])
async def test_each_dimension_is_honoured(dimension: int) -> None:
    (vector,) = await vectors("alpha beta", dimension=dimension)
    assert len(vector) == dimension
    assert abs(math.sqrt(sum(v * v for v in vector)) - 1.0) < 1e-9


async def test_case_and_unicode_form_do_not_matter() -> None:
    plain, upper, decomposed = await vectors(
        "Kvartalsrapport f\u00f6r 2025",
        "kvartalsrapport F\u00d6R 2025",
        "Kvartalsrapport fo\u0308r 2025",
    )
    assert plain == upper == decomposed


@pytest.mark.parametrize(
    ("query", "near", "far"),
    [
        ("rapport om l\u00f8nn", "l\u00f8nn og rapport", "unrelated words here"),
        ("annual budget review", "review of the budget", "totally different text"),
        (
            "m\u00e5nadens f\u00f6rs\u00e4ljning",
            "f\u00f6rs\u00e4ljning m\u00e5nadens",
            "helt annan text",
        ),
    ],
)
async def test_shared_words_are_closer(query: str, near: str, far: str) -> None:
    q, n, f = await vectors(query, near, far)
    assert cosine(q, n) > cosine(q, f)


@pytest.mark.parametrize(
    "text",
    [
        "hello world",
        "\u043f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
        "\u4f60\u597d \u4e16\u754c",
        "!!! ??? ...",
    ],
)
async def test_every_script_gives_a_non_zero_vector(text: str) -> None:
    (vector,) = await vectors(text)
    assert any(vector)


def test_tokens_that_cancel_still_give_a_non_zero_vector() -> None:
    cancelled = [
        lexical_vector(f"a{i} b{i}", 1) for i in range(40)
    ]  # dimension 1: signs often cancel
    assert all(any(v) for v in cancelled)


async def test_the_first_components_are_pinned() -> None:
    (vector,) = await vectors("alpha beta gamma", dimension=8)
    assert vector[:4] == pytest.approx((-0.5773502691896258, 0.5773502691896258, 0.0, 0.0))


async def test_purpose_does_not_change_the_vector() -> None:
    fake = FakeEmbedder(8)
    query = await embed(fake, ("same text",), "query", timeout=1.0)
    document = await embed(fake, ("same text",), "document", timeout=1.0)
    assert query == document


async def test_the_test_counters_and_scripts() -> None:
    fake = FakeEmbedder(8, max_batch=2)
    await embed(fake, ("a", "b", "c"), "query", timeout=1.0)
    assert fake.calls == [(2, "query"), (1, "query")]
    fake.fail_next("rate_limited")
    with pytest.raises(EmbeddingsFailed) as info:
        await embed(fake, ("a",), "query", timeout=1.0)
    assert info.value.reason == "rate_limited"
    fake.stall_next()
    with pytest.raises(EmbeddingsFailed) as stalled:
        await embed(fake, ("a",), "query", timeout=0.05)
    assert stalled.value.reason == "timeout"
    fake.answer_next("not vectors")
    with pytest.raises(EmbeddingsFailed) as bad:
        await embed(fake, ("a",), "query", timeout=1.0)
    assert bad.value.reason == "invalid_response"
    assert len(await vectors("fine")) == 1  # a script is used once
    await fake.aclose()
    await asyncio.sleep(0)
