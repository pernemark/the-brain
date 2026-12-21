"""The embedding report: figures per language, one JSON form and one Markdown summary (M11-5).

Reported, never gated. It names the model space by model, version, dimension and key, and holds
no document text, query text, prefix, endpoint or credential reference.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

from brain.core.embeddings import EmbeddingSpace
from brain.evaluation import embedding_calc as figures
from brain.evaluation import scorecard_calc as calc
from brain.evaluation.embedding_markdown import render_markdown
from brain.evaluation.embedding_set import LANGUAGES, EmbeddingSet
from brain.evaluation.run_check import check_run_belongs
from brain.evaluation.run_record import RecordedRun

__all__ = ["EmbeddingReport", "render_json", "render_markdown", "score_embeddings"]


@dataclass(frozen=True)
class EmbeddingReport:
    corpus: str
    origin: str
    set_digest: str
    space: tuple[tuple[str, str | int], ...]  # model, version, dimension, key
    documents: tuple[tuple[str, int], ...]
    queries: tuple[tuple[str, int], ...]
    cells: tuple[figures.Cell, ...]
    by_query_language: tuple[tuple[str, figures.Total], ...]
    monolingual: figures.Total
    cross_lingual: figures.Total
    retrieval: calc.Retrieval
    responsiveness: calc.Responsiveness
    query_timeout_millis: int
    failed: tuple[tuple[str, int, str], ...]  # task, index, error class name


def _per_language(counts: Counter[str]) -> tuple[tuple[str, int], ...]:
    return tuple((language, counts[language]) for language in LANGUAGES if counts[language])


def score_embeddings(
    embedding_set: EmbeddingSet,
    run: RecordedRun,
    space: EmbeddingSpace,
    *,
    query_timeout_millis: int,
) -> EmbeddingReport:
    check_run_belongs(embedding_set.tasks, run)
    all_cells = figures.cells(embedding_set, run)
    return EmbeddingReport(
        corpus=embedding_set.corpus,
        origin=embedding_set.origin,
        set_digest=embedding_set.digest,
        space=(
            ("model", space.model),
            ("version", space.version),
            ("dimension", space.dimension),
            ("key", space.key),
        ),
        documents=_per_language(Counter(d.language for d in embedding_set.documents)),
        queries=_per_language(Counter(embedding_set.query_languages.values())),
        cells=all_cells,
        by_query_language=figures.by_query_language(all_cells),
        monolingual=figures.monolingual(all_cells),
        cross_lingual=figures.cross_lingual(all_cells),
        retrieval=calc.retrieval(embedding_set.tasks, run),
        responsiveness=calc.responsiveness(run),
        query_timeout_millis=query_timeout_millis,
        failed=tuple((q.task, q.index, q.error or "Error") for q in calc.failed_queries(run)),
    )


def _total(total: figures.Total) -> dict[str, int]:
    return {"pairs": total.pairs, "at_1": total.at_1, "at_3": total.at_3, "at_10": total.at_10}


def render_json(report: EmbeddingReport) -> bytes:
    body = {
        "format": 1,
        "corpus": report.corpus,
        "origin": report.origin,
        "set_digest": report.set_digest,
        "space": dict(report.space),
        "documents": dict(report.documents),
        "queries": dict(report.queries),
        "cells": [
            {
                "query_language": c.query_language,
                "document_language": c.document_language,
                **_total(figures.Total(c.pairs, c.at_1, c.at_3, c.at_10)),
            }
            for c in report.cells
        ],
        "by_query_language": [
            {"query_language": language, **_total(total)}
            for language, total in report.by_query_language
        ],
        "monolingual": _total(report.monolingual),
        "cross_lingual": _total(report.cross_lingual),
        "retrieval": {
            "found": report.retrieval.found,
            "total": report.retrieval.total,
            "threshold": "80%",
            "met": report.retrieval.passed,
            "missed": [
                {"task": task, "links": list(links)} for task, links in report.retrieval.missed
            ],
        },
        "responsiveness": {
            "samples": report.responsiveness.samples,
            "p95_millis": report.responsiveness.p95_millis,
            "query_timeout_millis": report.query_timeout_millis,
        },
        "failed_queries": {
            "count": len(report.failed),
            "queries": [
                {"task": task, "index": index, "error": error}
                for task, index, error in report.failed
            ],
        },
        "gated": False,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
