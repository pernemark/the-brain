"""M11-5 criterion 4: hits per query language and document language. Synthetic data only."""

from __future__ import annotations

from pathlib import Path

from brain.evaluation import embedding_calc as calc
from brain.evaluation.embedding_set import EmbeddingSet
from brain.evaluation.run_record import HIT_LIMIT, RecordedQuery, RecordedRun
from tests.evaluation.embedding_support import build_set
from tests.evaluation.support import link


def filler(count: int) -> list[str]:
    return [link(f"filler{i}") for i in range(count)]


def run_of(embedding_set: EmbeddingSet, *queries: RecordedQuery) -> RecordedRun:
    return RecordedRun(embedding_set.corpus, embedding_set.tasks.digest, queries)


def test_the_last_cutoff_is_the_hit_limit() -> None:
    assert calc.CUTOFFS == (1, 3, 10)
    assert calc.CUTOFFS[-1] == HIT_LIMIT


def test_the_ranks_count_at_the_right_cutoffs(tmp_path: Path) -> None:
    names = ["r1", "r3", "r4", "r10", "r11"]
    docs = [(name, "en", name) for name in names]
    loaded = build_set(tmp_path, docs, {"t1": (["en"], names, 1)})
    links = filler(11)
    for name, position in zip(names, (0, 2, 3, 9, 10), strict=True):
        links[position] = link(name)
    (cell,) = calc.cells(loaded, run_of(loaded, RecordedQuery("t1", 0, tuple(links), 1, False)))
    assert (cell.pairs, cell.at_1, cell.at_3, cell.at_10) == (5, 1, 2, 4)


def test_one_query_against_two_document_languages_lands_in_two_cells(tmp_path: Path) -> None:
    docs = [("sv1", "sv", "x"), ("en1", "en", "y")]
    loaded = build_set(tmp_path, docs, {"t1": (["sv"], ["sv1", "en1"], 1)})
    query = RecordedQuery("t1", 0, (link("sv1"), link("en1")), 1, False)
    found = calc.cells(loaded, run_of(loaded, query))
    assert [(c.query_language, c.document_language) for c in found] == [("sv", "en"), ("sv", "sv")]
    assert [(c.pairs, c.at_1, c.at_3) for c in found] == [(1, 0, 1), (1, 1, 1)]


def test_a_failed_query_counts_its_pairs_and_no_hits(tmp_path: Path) -> None:
    loaded = build_set(tmp_path, [("a", "en", "x")], {"t1": (["en", "en"], ["a"], 2)})
    run = run_of(
        loaded,
        RecordedQuery("t1", 0, (), 1, True, "TimeoutError"),
        RecordedQuery("t1", 1, (link("a"),), 1, False),
    )
    (cell,) = calc.cells(loaded, run)
    assert (cell.pairs, cell.at_1, cell.at_10) == (2, 1, 1)


def test_a_failed_query_with_links_still_has_no_hits(tmp_path: Path) -> None:
    loaded = build_set(tmp_path, [("a", "en", "x")], {"t1": (["en"], ["a"], 1)})
    (cell,) = calc.cells(loaded, run_of(loaded, RecordedQuery("t1", 0, (link("a"),), 1, True, "E")))
    assert (cell.pairs, cell.at_10) == (1, 0)


def test_a_link_twice_in_one_query_counts_once_at_its_first_rank(tmp_path: Path) -> None:
    loaded = build_set(tmp_path, [("a", "en", "x"), ("b", "en", "y")], {"t1": (["en"], ["a"], 1)})
    links = (link("b"), link("a"), link("a"), link("b"))
    (cell,) = calc.cells(loaded, run_of(loaded, RecordedQuery("t1", 0, links, 1, False)))
    assert (cell.pairs, cell.at_1, cell.at_3, cell.at_10) == (1, 0, 1, 1)


def test_cells_without_pairs_are_omitted_and_sorted_by_language_order(tmp_path: Path) -> None:
    docs = [("a", "fi", "x"), ("b", "en", "y"), ("c", "sv", "z")]
    tasks = {"t1": (["nb"], ["a"], 1), "t2": (["en"], ["b"], 1), "t3": (["en"], ["c"], 1)}
    loaded = build_set(tmp_path, docs, tasks)
    queries = tuple(RecordedQuery(t, 0, (), 1, False) for t in ("t1", "t2", "t3"))
    found = calc.cells(loaded, run_of(loaded, *queries))
    assert [(c.query_language, c.document_language) for c in found] == [
        ("en", "en"),
        ("en", "sv"),
        ("nb", "fi"),
    ]


def test_the_aggregates_sum_the_cells(tmp_path: Path) -> None:
    docs = [("a", "en", "x"), ("b", "sv", "y"), ("c", "fi", "z")]
    tasks = {"t1": (["en"], ["a"], 1), "t2": (["sv", "en"], ["b"], 2), "t3": (["fi"], ["a"], 1)}
    loaded = build_set(tmp_path, docs, tasks)
    run = run_of(
        loaded,
        RecordedQuery("t1", 0, (link("a"),), 1, False),
        RecordedQuery("t2", 0, (link("b"),), 1, False),
        RecordedQuery("t2", 1, (link("a"), link("b")), 1, False),
        RecordedQuery("t3", 0, (), 1, False),
    )
    found = calc.cells(loaded, run)
    mono, cross = calc.monolingual(found), calc.cross_lingual(found)
    assert (mono.pairs, mono.at_1, mono.at_10) == (2, 2, 2)
    assert (cross.pairs, cross.at_1, cross.at_10) == (2, 0, 1)
    per = calc.by_query_language(found)
    assert [language for language, _ in per] == ["en", "sv", "fi"]
    for pick in ("pairs", "at_1", "at_3", "at_10"):
        total = sum(getattr(c, pick) for c in found)
        assert sum(getattr(t, pick) for _, t in per) == total
        assert getattr(mono, pick) + getattr(cross, pick) == total
