"""Hits per query language and document language (pure, integers only; no I/O) (M11-5).

A pair is one timed query and one essential source of its task. It is a hit at ``k`` when the
essential link is among the query's first ``k`` recorded links. A failed query keeps its pairs
and has no hits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.evaluation.embedding_set import LANGUAGES, EmbeddingSet
from brain.evaluation.run_record import HIT_LIMIT, RecordedRun

__all__ = [
    "CUTOFFS",
    "Cell",
    "Total",
    "by_query_language",
    "cells",
    "cross_lingual",
    "monolingual",
]

CUTOFFS: Final = (1, 3, HIT_LIMIT)


@dataclass(frozen=True)
class Total:
    pairs: int
    at_1: int
    at_3: int
    at_10: int


@dataclass(frozen=True)
class Cell:
    query_language: str
    document_language: str
    pairs: int
    at_1: int
    at_3: int
    at_10: int


def _rank(links: Sequence[str], link: str) -> int | None:
    """The position (from 0) of the first occurrence among the first ``HIT_LIMIT`` links."""
    for position, found in enumerate(links[:HIT_LIMIT]):
        if found == link:
            return position
    return None


def cells(embedding_set: EmbeddingSet, run: RecordedRun) -> tuple[Cell, ...]:
    """Counts per (query language, document language) cell that holds at least one pair."""
    language_of = {d.link: d.language for d in embedding_set.documents}
    essential = {t.id: [e.link for e in t.essential] for t in embedding_set.tasks.tasks}
    counts: dict[tuple[str, str], list[int]] = {}
    for query in run.queries:
        asked = embedding_set.query_languages[(query.task, query.index)]
        links = () if query.failed else query.links
        for target in essential[query.task]:
            row = counts.setdefault((asked, language_of[target]), [0, 0, 0, 0])
            row[0] += 1
            rank = _rank(links, target)
            for slot, cutoff in enumerate(CUTOFFS, start=1):
                if rank is not None and rank < cutoff:
                    row[slot] += 1
    order = {language: i for i, language in enumerate(LANGUAGES)}
    keys = sorted(counts, key=lambda pair: (order[pair[0]], order[pair[1]]))
    return tuple(Cell(q, d, *counts[(q, d)]) for q, d in keys)


def _total(selected: Sequence[Cell]) -> Total:
    return Total(
        sum(c.pairs for c in selected),
        sum(c.at_1 for c in selected),
        sum(c.at_3 for c in selected),
        sum(c.at_10 for c in selected),
    )


def by_query_language(all_cells: Sequence[Cell]) -> tuple[tuple[str, Total], ...]:
    """One total per query language that has a pair, in the order of ``LANGUAGES``."""
    return tuple(
        (language, _total([c for c in all_cells if c.query_language == language]))
        for language in LANGUAGES
        if any(c.query_language == language for c in all_cells)
    )


def monolingual(all_cells: Sequence[Cell]) -> Total:
    return _total([c for c in all_cells if c.query_language == c.document_language])


def cross_lingual(all_cells: Sequence[Cell]) -> Total:
    return _total([c for c in all_cells if c.query_language != c.document_language])
