"""Scorecard numbers (M11-1 criterion 5). Synthetic data only."""

from __future__ import annotations

from pathlib import Path

import pytest

from brain.evaluation import scorecard_calc as calc
from brain.evaluation.run_record import RecordedQuery, RecordedRun
from brain.evaluation.tasks import TaskSet, load_tasks
from tests.evaluation.support import link, task_text, write


def one_task(tmp_path: Path, n: int, forbidden: tuple[str, ...] = (), queries: int = 1) -> TaskSet:
    essential = tuple((f"e{i}", "web") for i in range(n))
    write(
        tmp_path, "t1", task_text("t1", queries=queries, essential=essential, forbidden=forbidden)
    )
    return load_tasks(tmp_path)


def run_of(tasks: TaskSet, *queries: RecordedQuery) -> RecordedRun:
    return RecordedRun(tasks.corpus, tasks.digest, queries)


def hits(*names: str, index: int = 0, failed: bool = False, millis: int = 5) -> RecordedQuery:
    error = "RuntimeError" if failed else None
    return RecordedQuery("t1", index, tuple(link(n) for n in names), millis, failed, error)


@pytest.mark.parametrize(("found", "passed"), [(16, True), (15, False)])
def test_eighty_percent_across_queries(tmp_path: Path, found: int, passed: bool) -> None:
    tasks = one_task(tmp_path, 20, queries=2)
    names = [f"e{i}" for i in range(found)]
    result = calc.retrieval(tasks, run_of(tasks, hits(*names[:8]), hits(*names[8:], index=1)))
    assert (result.found, result.total, result.passed) == (found, 20, passed)


def test_rank_ten_counts_rank_eleven_does_not(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 2)
    others = [f"x{i}" for i in range(9)]
    result = calc.retrieval(tasks, run_of(tasks, hits(*others, "e0", "e1")))
    assert result.found == 1
    assert result.missed == (("t1", (link("e1"),)),)


def test_found_by_second_query_duplicates_and_failures(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 1, queries=3)
    run = run_of(tasks, hits("x"), hits("e0", "e0", index=1), hits("e0", index=2, failed=True))
    assert calc.retrieval(tasks, run).found == 1
    failed_only = run_of(tasks, hits("x"), hits(index=1), hits(index=2, failed=True))
    assert calc.retrieval(tasks, failed_only).found == 0


def test_a_failed_query_counts_as_no_hits(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 1)
    bad = RecordedQuery("t1", 0, (link("e0"),), 1, True, "RuntimeError")  # cannot arise; be safe
    assert calc.retrieval(tasks, run_of(tasks, bad)).found == 0


def test_links_match_exactly(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 1)
    for other in (link("E0"), link("e0") + "/", " " + link("e0")):
        run = run_of(tasks, RecordedQuery("t1", 0, (other,), 1, False))
        assert calc.retrieval(tasks, run).found == 0


def test_by_type(tmp_path: Path) -> None:
    essential = (("w1", "web"), ("w2", "web"), ("g1", "github"), ("j1", "jira"))
    write(tmp_path, "t1", task_text("t1", essential=essential))
    tasks = load_tasks(tmp_path)
    result = calc.retrieval(tasks, run_of(tasks, hits("w1", "g1")))
    assert result.by_type == (("github", 1, 1), ("jira", 0, 1), ("web", 1, 2))


def test_p95() -> None:
    assert calc.p95_millis(list(range(1, 20))) is None
    assert calc.p95_millis(list(range(1, 21))) == 19
    assert calc.p95_millis(list(range(100, 0, -1))) == 95
    assert calc.p95_millis(list(range(1, 22))) == 20  # nearest rank rounds up, not down
    assert calc.p95_millis([]) is None


@pytest.mark.parametrize(("millis", "passed"), [(1999, True), (2000, False)])
def test_p95_limit(tmp_path: Path, millis: int, passed: bool) -> None:
    tasks = one_task(tmp_path, 1, queries=20)
    run = run_of(tasks, *[hits("e0", index=i, millis=millis) for i in range(20)])
    result = calc.responsiveness(run)
    assert (result.samples, result.p95_millis, result.passed) == (20, millis, passed)


def test_failed_queries_are_no_latency_samples(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 1, queries=20)
    run = run_of(tasks, *[hits(index=i, millis=1, failed=i == 0) for i in range(20)])
    assert calc.responsiveness(run).samples == 19
    assert calc.responsiveness(run).p95_millis is None


def test_access(tmp_path: Path) -> None:
    tasks = one_task(tmp_path, 1, forbidden=("f0", "f1"))
    clean = run_of(tasks, hits("e0"))
    leaked = run_of(tasks, hits("e0", "f1", "f1"))
    assert calc.access(tasks, clean, 0).passed
    assert calc.access(tasks, clean, 0).measured
    none = calc.access(tasks, clean, None)
    assert not none.measured
    assert not none.passed
    result = calc.access(tasks, leaked, 0)
    assert (result.probe_disclosures, result.passed) == (2, False)
    assert result.forbidden_hit == (("t1", (1,)),)
    assert not calc.access(tasks, clean, 1).passed


def parts(
    tmp_path: Path,
    *,
    found: bool = True,
    millis: int = 5,
    suite: int | None = 0,
    fail: bool = False,
    leak: bool = False,
) -> str:
    tasks = one_task(tmp_path, 1, forbidden=("f0",), queries=20)
    queries = [hits("e0" if found else "x", index=i, millis=millis) for i in range(20)]
    if fail:
        queries[3] = hits(index=3, failed=True)
    if leak:
        queries[5] = hits("e0", "f0", index=5)
    run = run_of(tasks, *queries)
    return calc.verdict(
        calc.retrieval(tasks, run),
        calc.responsiveness(run),
        calc.access(tasks, run, suite),
        len(calc.failed_queries(run)),
    )


def test_verdicts(tmp_path: Path) -> None:
    def fresh(name: str) -> Path:
        path = tmp_path / name
        path.mkdir()
        return path

    assert parts(fresh("a")) == "pass"
    assert parts(fresh("b"), suite=None) == "incomplete"
    assert parts(fresh("c"), found=False) == "fail"
    assert parts(fresh("d"), millis=2000) == "fail"
    assert parts(fresh("e"), suite=1) == "fail"
    assert parts(fresh("f"), fail=True) == "fail"
    assert parts(fresh("g"), found=False, suite=None) == "fail"
    assert parts(fresh("h"), suite=None, leak=True) == "fail"
