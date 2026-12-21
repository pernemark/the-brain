"""M11-5 criterion 3: the embedding retriever. Embedders are written in the test."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from brain.core.embeddings import EmbeddingsFailed, EmbeddingSpace
from brain.evaluation.embedding_retriever import EmbeddingRetriever, EvaluationAborted, SpaceChanged
from brain.evaluation.embedding_set import Document, InvalidEmbeddingSet
from brain.evaluation.harness import run_tasks
from brain.evaluation.tasks import Query, TaskSet, load_tasks
from tests.evaluation.embedding_support import VectorEmbedder, by_text
from tests.evaluation.support import link, task_text, write

pytestmark = pytest.mark.anyio

QUERY = Query("q", (), "t", 0)


def doc(name: str, text: str) -> Document:
    return Document(link(name), "en", text)


async def ranked(
    vectors: Mapping[str, tuple[float, ...]], docs: list[Document], limit: int = 10
) -> list[str]:
    embedder = VectorEmbedder(by_text(vectors))
    retriever = await EmbeddingRetriever.prepare(embedder, docs)
    hits = await retriever.search("planner", QUERY, limit)
    return [hit.link.rsplit("/", 1)[1] for hit in hits]


async def test_the_ranking_follows_hand_computed_cosines() -> None:
    vectors = {"a": (1.0, 0.0), "b": (0.6, 0.8), "c": (0.0, 1.0), "q": (1.0, 0.1)}
    docs = [doc("c", "c"), doc("a", "a"), doc("b", "b")]
    assert await ranked(vectors, docs) == ["a", "b", "c"]
    assert await ranked({**vectors, "q": (0.0, 1.0)}, docs) == ["c", "b", "a"]


async def test_a_tie_is_broken_by_link_not_by_input_order() -> None:
    vectors = {"z": (1.0, 0.0), "m": (1.0, 0.0), "a": (1.0, 0.0), "q": (1.0, 0.0)}
    docs = [doc("z", "z"), doc("m", "m"), doc("a", "a")]
    assert await ranked(vectors, docs) == ["a", "m", "z"]


async def test_the_limit_bounds_the_hits() -> None:
    vectors = {f"d{i}": (1.0, float(i)) for i in range(5)} | {"q": (1.0, 0.0)}
    docs = [doc(f"d{i}", f"d{i}") for i in range(5)]
    assert len(await ranked(vectors, docs, 3)) == 3
    assert len(await ranked(vectors, docs, 50)) == 5


async def test_documents_are_embedded_as_documents_and_queries_as_queries() -> None:
    def answer(text: str, purpose: str) -> tuple[float, ...]:
        table = {
            ("a", "document"): (1.0, 0.0),
            ("a", "query"): (0.0, 1.0),
            ("b", "document"): (0.0, 1.0),
            ("b", "query"): (1.0, 0.0),
            ("q", "query"): (1.0, 0.0),
        }
        return table[(text, purpose)]

    embedder = VectorEmbedder(answer)
    retriever = await EmbeddingRetriever.prepare(embedder, [doc("a", "a"), doc("b", "b")])
    hits = await retriever.search("planner", QUERY, 10)
    assert hits[0].link == link("a")
    assert embedder.calls == [(2, "document"), (1, "query")]


async def test_many_documents_are_embedded_in_slices_of_1024() -> None:
    docs = [doc(f"d{i}", f"d{i}") for i in range(2500)]
    embedder = VectorEmbedder(lambda text, purpose: (1.0, 0.0), max_batch=1024)
    await EmbeddingRetriever.prepare(embedder, docs)
    assert embedder.calls == [(1024, "document"), (1024, "document"), (452, "document")]


async def test_a_document_over_the_limit_is_refused_before_any_call() -> None:
    embedder = VectorEmbedder(lambda text, purpose: (1.0, 0.0), max_text_chars=10)
    with pytest.raises(InvalidEmbeddingSet):
        await EmbeddingRetriever.prepare(embedder, [doc("a", "a"), doc("b", "x" * 11)])
    assert embedder.calls == []
    await EmbeddingRetriever.prepare(embedder, [doc("a", "x" * 10)])
    assert embedder.calls == [(1, "document")]


async def test_a_failing_document_call_aborts_with_fixed_text() -> None:
    embedder = VectorEmbedder(lambda text, purpose: (1.0, 0.0))
    embedder.raises = lambda texts, purpose: EmbeddingsFailed("timeout")
    with pytest.raises(EvaluationAborted) as info:
        await EmbeddingRetriever.prepare(embedder, [doc("a", "a")])
    assert info.value.reason == "timeout"
    assert str(info.value) == str(EmbeddingsFailed("timeout"))
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


async def test_an_adapter_exception_text_is_never_kept() -> None:
    embedder = VectorEmbedder(lambda text, purpose: (1.0, 0.0))
    embedder.raises = lambda texts, purpose: RuntimeError("CANARY-ADAPTER-TEXT")
    with pytest.raises(EvaluationAborted) as info:
        await EmbeddingRetriever.prepare(embedder, [doc("a", "a")])
    assert info.value.reason == "adapter_error"
    assert "CANARY" not in str(info.value)
    assert info.value.__cause__ is None
    assert info.value.__context__ is None


async def test_a_wrong_dimension_answer_aborts_with_invalid_response() -> None:
    embedder = VectorEmbedder(lambda text, purpose: (1.0, 0.0))
    embedder.wrong = lambda purpose: True
    with pytest.raises(EvaluationAborted) as info:
        await EmbeddingRetriever.prepare(embedder, [doc("a", "a")])
    assert info.value.reason == "invalid_response"


def tasks_of(directory: Path) -> TaskSet:
    write(directory, "t1", task_text("t1", queries=2))
    return load_tasks(directory)


async def test_a_failing_query_is_recorded_and_the_next_one_runs(tmp_path: Path) -> None:
    vectors = {"a": (1.0, 0.0), "query 0": (1.0, 0.0), "query 1": (1.0, 0.0)}
    embedder = VectorEmbedder(by_text(vectors))
    retriever = await EmbeddingRetriever.prepare(embedder, [doc("one", "a")])
    embedder.raises = lambda texts, purpose: (
        EmbeddingsFailed("unavailable") if texts == ("query 0",) else None
    )
    run = await run_tasks(tasks_of(tmp_path), retriever)
    first, second = run.queries
    assert (first.failed, first.error) == (True, "EmbeddingsFailed")
    assert (second.failed, second.links) == (False, (link("one"),))


async def test_a_wrong_dimension_query_answer_is_a_failed_query(tmp_path: Path) -> None:
    embedder = VectorEmbedder(by_text({"a": (1.0, 0.0)}))
    retriever = await EmbeddingRetriever.prepare(embedder, [doc("one", "a")])
    embedder.wrong = lambda purpose: purpose == "query"
    run = await run_tasks(tasks_of(tmp_path), retriever)
    assert {(q.failed, q.error) for q in run.queries} == {(True, "EmbeddingsFailed")}


async def test_a_query_vector_from_another_space_raises() -> None:
    vectors = {"a": (1.0, 0.0), "q": (1.0, 0.0)}
    embedder = VectorEmbedder(by_text(vectors))
    retriever = await EmbeddingRetriever.prepare(embedder, [doc("one", "a")])
    embedder.space = EmbeddingSpace("test-model", "2", 2)
    with pytest.raises(SpaceChanged):
        await retriever.search("planner", QUERY, 10)


async def test_the_warm_up_does_not_embed_the_documents_again(tmp_path: Path) -> None:
    vectors = {"a": (1.0, 0.0), "query 0": (1.0, 0.0), "query 1": (1.0, 0.0)}
    embedder = VectorEmbedder(by_text(vectors))
    retriever = await EmbeddingRetriever.prepare(embedder, [doc("one", "a")])
    await run_tasks(tasks_of(tmp_path), retriever)
    purposes = [purpose for _, purpose in embedder.calls]
    assert purposes.count("document") == 1
    assert purposes.count("query") == 4  # two queries, warm-up and timed pass
    assert retriever.space == embedder.space
