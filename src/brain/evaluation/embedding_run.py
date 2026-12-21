"""Evaluate an embedder on a set: embed, run the M11-1 harness, score by language (M11-5)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable

from brain.core.embeddings import Embedder
from brain.evaluation.embedding_report import EmbeddingReport, score_embeddings
from brain.evaluation.embedding_retriever import EmbeddingRetriever
from brain.evaluation.embedding_set import EmbeddingSet
from brain.evaluation.harness import run_tasks
from brain.evaluation.run_record import RecordedRun

__all__ = ["evaluate_embeddings"]


async def evaluate_embeddings(
    embedding_set: EmbeddingSet,
    embedder: Embedder,
    *,
    clock: Callable[[], float] = time.perf_counter,
    query_timeout: float = 30.0,
    document_timeout: float = 300.0,
) -> tuple[RecordedRun, EmbeddingReport]:
    """The caller owns ``embedder`` and closes it; this never does."""
    retriever = await EmbeddingRetriever.prepare(
        embedder,
        embedding_set.documents,
        timeout=document_timeout,
        query_timeout=query_timeout,
    )
    run = await run_tasks(embedding_set.tasks, retriever, clock=clock, timeout=query_timeout)
    report = score_embeddings(
        embedding_set,
        run,
        retriever.space,
        query_timeout_millis=math.ceil(query_timeout * 1000),
    )
    return run, report
