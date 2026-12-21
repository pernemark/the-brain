"""M11-5 criterion 5: the embedding report. Synthetic data only; canaries must not leak."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from brain.core.embeddings import EmbeddingSpace
from brain.evaluation.embedding_report import render_json, render_markdown, score_embeddings
from brain.evaluation.embedding_set import EmbeddingSet, load_embedding_set
from brain.evaluation.run_record import InvalidRun, RecordedQuery, RecordedRun, dump_run, load_run
from tests.evaluation.embedding_support import write_set
from tests.evaluation.support import link

SET = """\
format = 1
corpus = "synthetic-test"
origin = "synthetic"
[[documents]]
link = "https://a.example.org/one"
language = "en"
text = "CANARY-DOCUMENT"
[[documents]]
link = "https://a.example.org/two"
language = "sv"
text = "beta"
[query_languages]
t1 = ["en", "sv"]
"""
TASK = """\
format = 1
id = "t1"
title = "CANARY-TITLE"
origin = "synthetic"
corpus = "synthetic-test"
caller = "planner"
work_item = "CANARY-WORK-ITEM"
[[queries]]
text = "CANARY-QUERY"
[[queries]]
text = "second"
[[essential]]
link = "https://a.example.org/one"
source_type = "web"
marked_by = "reviewer-a"
note = "CANARY-NOTE"
[[essential]]
link = "https://a.example.org/two"
source_type = "web"
marked_by = "reviewer-a"
"""
SPACE = EmbeddingSpace("test-model", "1", 4, "CANARY-QUERY-PREFIX", "CANARY-DOCUMENT-PREFIX")


def fixture(tmp_path: Path) -> tuple[EmbeddingSet, RecordedRun]:
    directory = write_set(tmp_path / "s", SET, {"t1": TASK})
    loaded = load_embedding_set(directory)
    run = RecordedRun(
        "synthetic-test",
        loaded.tasks.digest,
        (
            RecordedQuery("t1", 0, (link("one"), link("two")), 40, False),
            RecordedQuery("t1", 1, (), 7, True, "TimeoutError"),
        ),
    )
    return loaded, run


def report_bytes(loaded: EmbeddingSet, run: RecordedRun) -> bytes:
    return render_json(score_embeddings(loaded, run, SPACE, query_timeout_millis=30000))


def test_the_json_is_the_golden_form(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    expected = (
        '{"format":1,"corpus":"synthetic-test","origin":"synthetic","set_digest":"'
        + loaded.digest
        + '","space":{"model":"test-model","version":"1","dimension":4,"key":"'
        + SPACE.key
        + '"},"documents":{"en":1,"sv":1},"queries":{"en":1,"sv":1},'
        '"cells":[{"query_language":"en","document_language":"en","pairs":1,"at_1":1,'
        '"at_3":1,"at_10":1},{"query_language":"en","document_language":"sv","pairs":1,'
        '"at_1":0,"at_3":1,"at_10":1},{"query_language":"sv","document_language":"en",'
        '"pairs":1,"at_1":0,"at_3":0,"at_10":0},{"query_language":"sv",'
        '"document_language":"sv","pairs":1,"at_1":0,"at_3":0,"at_10":0}],'
        '"by_query_language":[{"query_language":"en","pairs":2,"at_1":1,"at_3":2,"at_10":2},'
        '{"query_language":"sv","pairs":2,"at_1":0,"at_3":0,"at_10":0}],'
        '"monolingual":{"pairs":2,"at_1":1,"at_3":1,"at_10":1},'
        '"cross_lingual":{"pairs":2,"at_1":0,"at_3":1,"at_10":1},'
        '"retrieval":{"found":2,"total":2,"threshold":"80%","met":true,"missed":[]},'
        '"responsiveness":{"samples":1,"p95_millis":null,"query_timeout_millis":30000},'
        '"failed_queries":{"count":1,"queries":[{"task":"t1","index":1,"error":"TimeoutError"}]},'
        '"gated":false}'
    )
    assert report_bytes(loaded, run).decode("utf-8") == expected


def test_the_markdown_is_the_golden_form(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    text = render_markdown(score_embeddings(loaded, run, SPACE, query_timeout_millis=30000))
    expected = f"""\
# Embedding evaluation

Space: model `test-model`, version `1`, dimension 4, key `{SPACE.key}`.

This report is not gated: it gives counts and no verdict.

Corpus `synthetic-test` (synthetic), set `{loaded.digest}`.

## Hits at 10 per query language and document language

| query language \\ document language | en | sv |
|---|---|---|
| en | 1/1 (100%) | 1/1 (100%) |
| sv | 0/1 (0%) | 0/1 (0%) |

## Totals

| group | pairs | at 1 | at 3 | at 10 |
|---|---|---|---|---|
| en | 2 | 1/2 (50%) | 2/2 (100%) | 2/2 (100%) |
| sv | 2 | 0/2 (0%) | 0/2 (0%) | 0/2 (0%) |
| monolingual | 2 | 1/2 (50%) | 1/2 (50%) | 1/2 (50%) |
| cross-lingual | 2 | 0/2 (0%) | 1/2 (50%) | 1/2 (50%) |

Essential sources found in the first ten hits: 2 of 2; the 80% figure is met (for information only).

p95 per query: not measured (query time-out 30000 ms; reported only).

Failed queries: 1.
- `t1` query 1: TimeoutError
"""
    assert text == expected


def test_scoring_twice_and_a_replayed_run_give_identical_bytes(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    first = report_bytes(loaded, run)
    assert report_bytes(loaded, run) == first
    assert report_bytes(loaded, load_run(dump_run(run))) == first


def test_a_run_of_another_set_is_refused(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    wrong = {
        "digest": replace(run, task_set_digest="0" * 64),
        "corpus": replace(run, corpus="synthetic-other"),
        "missing query": replace(run, queries=run.queries[:1]),
        "extra query": replace(run, queries=(*run.queries, RecordedQuery("t1", 2, (), 1, False))),
        "order": replace(run, queries=run.queries[::-1]),
    }
    for run_of_another in wrong.values():
        with pytest.raises(InvalidRun):
            report_bytes(loaded, run_of_another)


def test_no_canary_reaches_either_output(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    report = score_embeddings(loaded, run, SPACE, query_timeout_millis=30000)
    for output in (render_json(report).decode("utf-8"), render_markdown(report)):
        assert "CANARY" not in output


def test_a_missed_essential_link_appears(tmp_path: Path) -> None:
    loaded, run = fixture(tmp_path)
    missed = replace(
        run, queries=(RecordedQuery("t1", 0, (link("one"),), 1, False), run.queries[1])
    )
    report = score_embeddings(loaded, missed, SPACE, query_timeout_millis=1000)
    assert link("two") in render_json(report).decode("utf-8")
    assert report.retrieval.passed is False
    assert "not met" in render_markdown(report)
