"""Tests of scripts/dev/scorecard_gate.py on made-up runs and JUnit files (M11-4 criteria 3, 4).

The task set and the manifest are the repository's; the hits, times and suite results are made up.
Outside `testpaths`, so CI runs it by name in the `static` job.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import ci_shards
import pytest
import scorecard_gate as gate

from brain.evaluation.run_record import RecordedQuery, RecordedRun, dump_run
from brain.evaluation.tasks import TaskSet, load_tasks

ROOT = gate.ROOT
TASKS = load_tasks(ROOT / "evaluation" / "tasks")
ESSENTIAL = sum(len(t.essential) for t in TASKS.tasks)
CONNECTOR_LAGS = [
    {
        "connector_type": kind,
        "changes_millis": 5,
        "revocations_millis": None if kind == "web" else 6,
        "deletions_millis": 7,
    }
    for kind in gate.CONNECTORS
]
LAG = {
    "format": 1,
    "connectors": CONNECTOR_LAGS,
    "reasons": ["web: the replayed pages are public"],
}


def made_run(tasks: TaskSet = TASKS, *, found: int = ESSENTIAL, millis: int = 100) -> RecordedRun:
    """A run that finds the first ``found`` essential sources, by the first query of each task."""
    left = found
    queries = []
    for task in tasks.tasks:
        hits = [e.link for e in task.essential][: max(left, 0)]
        left -= len(task.essential)
        for index, _ in enumerate(task.queries):
            links = tuple(hits) if index == 0 else ()
            queries.append(RecordedQuery(task.id, index, links, millis, False))
    return RecordedRun(tasks.corpus, tasks.digest, tuple(queries))


def case(module: str, inner: str = "") -> str:
    return f'<testcase classname="{module}" name="test_x">{inner}</testcase>'


def junit(directory: Path, cases: list[str]) -> None:
    directory.mkdir(exist_ok=True)
    (directory / "junit-srcs.xml").write_text(
        f"<testsuites><testsuite>{''.join(cases)}</testsuite></testsuites>", encoding="utf-8"
    )


class Inputs:
    def __init__(self, tmp: Path, run: RecordedRun | None = None) -> None:
        self.run, self.junit, self.out = tmp / "run", tmp / "junit", tmp / "out"
        self.run.mkdir()
        self.write(run or made_run())
        (self.run / "lag.json").write_text(json.dumps(LAG), encoding="utf-8")
        junit(self.junit, [case(m) for m in gate.leak_modules(ROOT)])

    def write(self, run: RecordedRun) -> None:
        (self.run / "run.json").write_bytes(dump_run(run))

    def exit(self, root: Path = ROOT) -> int:
        return gate.main([str(self.run), str(self.junit), str(self.out)], root=root)


def test_a_run_in_which_everything_holds_passes(tmp_path: Path) -> None:
    inputs = Inputs(tmp_path)
    assert inputs.exit() == 0
    body = json.loads((inputs.out / "scorecard.json").read_bytes())
    assert body["verdict"] == "pass"
    assert body["access"]["suite_disclosures"] == 0
    assert [e["connector_type"] for e in body["lag"]["connectors"]] == list(gate.CONNECTORS)
    text = (inputs.out / "scorecard.md").read_text(encoding="utf-8")
    assert text.startswith("# Scorecard: pass\n")
    for notice in (gate.WORTH, gate.LAG_IS_A_REPLAY, "web: the replayed pages are public"):
        assert notice in text
    assert text.index(gate.WORTH) < text.index("## Retrieval quality")


def red(inputs: Inputs, capsys: pytest.CaptureFixture[str], line: str, code: int = 1) -> None:
    assert inputs.exit() == code
    assert line in capsys.readouterr().err


@pytest.mark.parametrize(
    ("run", "line"),
    [
        # 37 of 47 is 79%.
        (made_run(found=37), "retrieval quality: 37 of 47 is under 80%"),
        (made_run(millis=2000), "responsiveness: p95 2000 ms"),
        (
            replace(made_run(), unopened=((TASKS.tasks[0].id, 0, "ExcerptNotInText"),)),
            "failed queries: 1",
        ),
    ],
)
def test_red_by_the_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], run: RecordedRun, line: str
) -> None:
    red(Inputs(tmp_path, run), capsys, line)


def test_red_by_a_hit_on_a_forbidden_link(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    task = next(t for t in TASKS.tasks if t.forbidden)
    run = made_run()
    queries = tuple(
        replace(q, links=(*q.links, task.forbidden[0].link)) if q.task == task.id else q
        for q in run.queries
    )
    red(Inputs(tmp_path, replace(run, queries=queries)), capsys, "hits on a forbidden link")


def test_a_hit_outside_the_corpus_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = made_run()
    first = replace(run.queries[0], links=(*run.queries[0].links, "https://example.test/other"))
    inputs = Inputs(tmp_path, replace(run, queries=(first, *run.queries[1:])))
    red(inputs, capsys, "a hit is not of the corpus of the manifest", code=2)


@pytest.mark.parametrize(
    ("change", "line"),
    [
        (lambda m: [case(m[0], "<failure/>"), *map(case, m[1:])], "1 failures in the leak"),
        (lambda m: [case(m[0], "<error/>"), *map(case, m[1:])], "1 failures in the leak"),
        (lambda m: [*map(case, m[1:])], "not measured, no case of"),
        (lambda m: [case(m[0], "<skipped/>"), *map(case, m)], "was skipped"),
        (
            lambda m: [f'<testcase classname="" name="{m[0]}"><error/></testcase>', *map(case, m)],
            "1 failures in the leak",
        ),
    ],
)
def test_red_by_the_leak_suites(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    change: Callable[[list[str]], list[str]],
    line: str,
) -> None:
    inputs = Inputs(tmp_path)
    junit(inputs.junit, change(gate.leak_modules(ROOT)))
    red(inputs, capsys, line)


def test_a_case_in_a_class_counts_for_its_module(tmp_path: Path) -> None:
    inputs = Inputs(tmp_path)
    junit(inputs.junit, [case(f"{m}.TestThings") for m in gate.leak_modules(ROOT)])
    assert inputs.exit() == 0


def test_a_module_added_to_a_suite_and_run_nowhere_is_not_measured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = Inputs(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "evaluation").symlink_to(ROOT / "evaluation")
    for suite in gate.LEAK_SUITES:
        (repo / suite).mkdir(parents=True)
    for module in gate.leak_modules(ROOT):
        (repo / f"{module.replace('.', '/')}.py").touch()
    assert inputs.exit(repo) == 0
    (repo / "tests" / "mcp" / "leak" / "test_new.py").touch()
    assert inputs.exit(repo) == 1
    assert "no case of tests.mcp.leak.test_new" in capsys.readouterr().err


def test_every_module_of_the_suites_is_in_a_shard_of_the_real_map() -> None:
    # One selection for each pytest process of a shard (M12-121).
    selections = [
        selection.split()
        for shard in ci_shards.load_map(ci_shards.DEFAULT_MAP)
        for selection in ci_shards.parts(shard).values()
    ]
    for module in gate.leak_modules(ROOT):
        path = f"{module.replace('.', '/')}.py"
        assert any(
            any(path == a or path.startswith(f"{a.rstrip('/')}/") for a in args)
            and f"--ignore={path}" not in args
            for args in selections
        ), path


@pytest.mark.parametrize(
    "spoil",
    [
        lambda i: (i.run / "run.json").unlink(),
        lambda i: i.write(replace(made_run(), task_set_digest="0" * 64)),
        lambda i: (i.run / "lag.json").unlink(),
        lambda i: (i.run / "lag.json").write_text("not json"),
        lambda i: (i.run / "lag.json").write_text(
            json.dumps(LAG | {"connectors": CONNECTOR_LAGS[1:]})
        ),
        lambda i: (i.run / "lag.json").write_text(json.dumps(LAG | {"reasons": []})),
        lambda i: (i.junit / "junit-page.xml").write_text("<testsuites>"),
    ],
)
def test_an_input_that_cannot_be_judged_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], spoil: Callable[[Inputs], object]
) -> None:
    inputs = Inputs(tmp_path)
    spoil(inputs)
    assert inputs.exit() == 2
    assert "scorecard: refused, " in capsys.readouterr().err
    assert not inputs.out.exists()


def test_no_junit_file_at_all_is_not_measured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    inputs = Inputs(tmp_path)
    (inputs.junit / "junit-srcs.xml").unlink()
    red(inputs, capsys, "access: not measured")
    assert "Scorecard: incomplete" in (inputs.out / "scorecard.md").read_text(encoding="utf-8")
