"""The scorecard, its JSON and Markdown (M11-1 criterion 6). Synthetic data only."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from brain.evaluation.run_record import InvalidRun, RecordedQuery, RecordedRun
from brain.evaluation.scorecard import Lag, render_json, render_markdown, score
from brain.evaluation.tasks import TaskSet, load_tasks
from tests.evaluation.support import link, write

TASK = """\
format = 1
id = "t1"
title = "CANARY-TITLE"
origin = "public-corpus"
corpus = "synthetic-test"
caller = "planner"
work_item = "CANARY-WORK-ITEM"
[[queries]]
text = "CANARY-QUERY"
[[queries]]
text = "second"
[[essential]]
link = "https://a.example.org/web1"
source_type = "web"
marked_by = "reviewer-a"
note = "CANARY-NOTE"
[[essential]]
link = "https://a.example.org/gh1"
source_type = "github"
marked_by = "reviewer-a"
[[forbidden]]
link = "https://a.example.org/CANARY-FORBIDDEN"
note = "CANARY-FNOTE"
"""


def fixture(tmp_path: Path) -> tuple[TaskSet, RecordedRun]:
    write(tmp_path, "t1", TASK)
    tasks = load_tasks(tmp_path)
    run = RecordedRun(
        "synthetic-test",
        tasks.digest,
        (
            RecordedQuery("t1", 0, (link("web1"), link("CANARY-FORBIDDEN")), 40, False),
            RecordedQuery("t1", 1, (), 7, True, "TimeoutError"),
        ),
    )
    return tasks, run


def golden_json(digest: str) -> str:
    return (
        '{"format":1,"corpus":"synthetic-test","task_set_digest":"' + digest + '",'
        '"verdict":"fail","retrieval":{"found":1,"total":2,"threshold":"80%","passed":false,'
        '"by_type":[{"type":"github","found":0,"total":1},{"type":"web","found":1,"total":1}],'
        '"missed":[{"task":"t1","links":["https://a.example.org/gh1"]}]},'
        '"responsiveness":{"samples":1,"p95_millis":null,"limit_millis":2000,"passed":false},'
        '"access":{"probe_disclosures":1,"suite_disclosures":null,"measured":false,"passed":false,'
        '"forbidden_hit":[{"task":"t1","entries":[0]}]},'
        '"lag":{"measured":true,"connectors":[{"connector_type":"web","changes_millis":1500,'
        '"revocations_millis":null,"deletions_millis":null}]},'
        '"failed_queries":{"count":1,"queries":[{"task":"t1","index":1,"error":"TimeoutError"}]}}'
    )


def test_golden_json_and_markdown(tmp_path: Path) -> None:
    tasks, run = fixture(tmp_path)
    card = score(tasks, run, lag=[Lag("web", changes_millis=1500)])
    assert render_json(card).decode() == golden_json(tasks.digest)
    assert (
        render_markdown(card)
        == f"""\
# Scorecard: fail

Corpus `synthetic-test`, task set `{tasks.digest}`.

## Retrieval quality

| Source type | Found | Essential |
| --- | --- | --- |
| github | 0 | 1 |
| web | 1 | 1 |
| all | 1 | 2 |

Threshold 80%: fail.

Missed in `t1`:
- https://a.example.org/gh1

## Responsiveness

| Samples | Warm p95 | Limit | Result |
| --- | --- | --- | --- |
| 1 | not measured | 2000 ms | not measured |

## Access

| Probe disclosures | Leak suite disclosures | Result |
| --- | --- | --- |
| 1 | not measured | fail |

## Ingestion lag (reported, not gated)

| Connector | Changes | Revocations | Deletions |
| --- | --- | --- | --- |
| web | 1500 ms | not measured | not measured |

## Failed queries

- `t1` query 1: TimeoutError
"""
    )


def test_deterministic_and_no_canaries(tmp_path: Path) -> None:
    tasks, run = fixture(tmp_path)
    first = score(tasks, run, suite_disclosures=0)
    second = score(tasks, run, suite_disclosures=0)
    assert render_json(first) == render_json(second)
    assert render_markdown(first) == render_markdown(second)
    shown = render_json(first).decode() + render_markdown(first)
    assert "CANARY" not in shown
    assert link("gh1") in shown  # missed essential links are public and shown
    json.loads(render_json(first))


def test_empty_lag_is_not_measured(tmp_path: Path) -> None:
    tasks, run = fixture(tmp_path)
    card = score(tasks, run)
    assert json.loads(render_json(card))["lag"] == {"measured": False, "connectors": []}
    assert "not measured" in render_markdown(card)


def test_unmeasured_line_is_incomplete_not_pass(tmp_path: Path) -> None:
    write(
        tmp_path,
        "t1",
        TASK.replace("CANARY-FORBIDDEN", "other").replace("[[forbidden]]", "[[forbidden]]"),
    )
    tasks = load_tasks(tmp_path)
    run = RecordedRun(
        tasks.corpus,
        tasks.digest,
        (
            RecordedQuery("t1", 0, (link("web1"), link("gh1")), 4, False),
            RecordedQuery("t1", 1, (link("web1"),), 4, False),
        ),
    )
    assert score(tasks, run, suite_disclosures=0).verdict == "incomplete"  # 2 samples: no p95
    assert score(tasks, run).verdict == "incomplete"


def test_foreign_runs_are_refused(tmp_path: Path) -> None:
    tasks, run = fixture(tmp_path)
    for bad in (
        replace(run, task_set_digest="0" * 64),
        replace(run, corpus="other"),
        replace(run, queries=run.queries[:1]),
        replace(run, queries=(*run.queries, RecordedQuery("t1", 2, (), 1, False))),
        replace(run, queries=run.queries[::-1]),
        replace(run, format=2),
    ):
        with pytest.raises(InvalidRun):
            score(tasks, bad)


@pytest.mark.parametrize(
    "extra",
    [
        {"suite_disclosures": -1},
        {"suite_disclosures": True},
        {"lag": [Lag("Bad Name")]},
        {"lag": [Lag("web", changes_millis=-1)]},
    ],
)
def test_bad_inputs_refused(tmp_path: Path, extra: dict[str, object]) -> None:
    tasks, run = fixture(tmp_path)
    with pytest.raises(InvalidRun):
        score(tasks, run, **extra)  # type: ignore[arg-type]


def test_forbidden_hit_without_suite_figure_is_a_failure_in_both_outputs(tmp_path: Path) -> None:
    tasks, run = fixture(tmp_path)
    card = score(tasks, run)
    assert card.verdict == "fail"
    assert json.loads(render_json(card))["verdict"] == "fail"
    assert "| 1 | not measured | fail |" in render_markdown(card)
