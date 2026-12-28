"""A synthetic run is never judged (M11-6 decision 3 and criterion 3). Synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.evaluation.command_config import InvalidConfig, check_corpus, load_manifest
from brain.evaluation.run_record import InvalidRun, RecordedQuery, RecordedRun
from brain.evaluation.scorecard import render_json, render_markdown, score
from brain.evaluation.tasks import TaskSet, load_tasks
from tests.evaluation.support import link, task_text, write

NOTICE = (
    "Synthetic corpus: shows that the parts work together, and nothing about quality on real text."
)


def made(directory: Path, origin: str) -> tuple[TaskSet, RecordedRun]:
    """Twenty queries that all find their item, so a public corpus would be judged ``pass``."""
    directory.mkdir(exist_ok=True)
    write(directory, "t1", task_text(queries=20, origin=origin))
    tasks = load_tasks(directory)
    queries = tuple(RecordedQuery("t1", i, (link("one"),), 5, False) for i in range(20))
    return tasks, RecordedRun(tasks.corpus, tasks.digest, queries)


def test_the_same_record_is_judged_only_for_a_public_corpus(tmp_path: Path) -> None:
    tasks, run = made(tmp_path / "public", "public-corpus")
    public = score(tasks, run, suite_disclosures=0, origin="public-corpus")
    assert public.verdict == "pass"
    assert "Threshold 80%: pass." in render_markdown(public)
    assert json.loads(render_json(public))["retrieval"]["passed"] is True

    for card in (
        score(tasks, run, suite_disclosures=0, origin="synthetic"),
        score(*made(tmp_path / "synthetic", "synthetic"), suite_disclosures=0),
    ):
        body = json.loads(render_json(card))
        text = render_markdown(card)
        assert card.verdict == body["verdict"] == "not judged"
        assert body["notice"] == NOTICE
        assert NOTICE in text
        assert "pass" not in (render_json(card).decode() + text).lower()
        assert text.startswith("# Scorecard: not judged")
        assert (body["retrieval"]["found"], body["responsiveness"]["p95_millis"]) == (1, 5)


def test_a_failure_after_the_run_counts_and_keeps_the_disclosure(tmp_path: Path) -> None:
    write(tmp_path, "t1", task_text(forbidden=("secret",), origin="public-corpus"))
    tasks = load_tasks(tmp_path)
    links = (link("one"), link("secret"))
    run = RecordedRun(tasks.corpus, tasks.digest, (RecordedQuery("t1", 0, links, 5, False),))
    card = score(tasks, run, failures=[("t1", 0, "HitNotOpened")])
    assert card.failed == (("t1", 0, "HitNotOpened"),)
    assert card.retrieval.found == 0
    assert card.access.probe_disclosures == 1
    with pytest.raises(InvalidRun):
        score(tasks, run, failures=[("t1", 1, "HitNotOpened")])


def test_a_manifest_that_does_not_fit_is_refused(tmp_path: Path) -> None:
    tasks, run = made(tmp_path, "synthetic")
    path = tmp_path / "manifest.toml.txt"

    def manifest(
        corpus: str = "synthetic-test", origin: str = "synthetic", name: str = "one"
    ) -> None:
        path.write_text(
            f'format = 1\ncorpus = "{corpus}"\norigin = "{origin}"\nlinks = ["{link(name)}"]\n'
        )

    manifest()
    check_corpus(load_manifest(path), tasks, run)
    for changed in ({"corpus": "other"}, {"origin": "public-corpus"}, {"name": "two"}):
        manifest(**changed)
        with pytest.raises(InvalidConfig):
            check_corpus(load_manifest(path), tasks)
    manifest()
    stray = RecordedQuery("t1", 0, (link("stray"),), 5, False)
    with pytest.raises(InvalidConfig):
        check_corpus(
            load_manifest(path), tasks, RecordedRun(run.corpus, run.task_set_digest, (stray,))
        )
