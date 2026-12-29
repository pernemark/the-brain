"""The shipped example tasks (M11-1 criterion 7)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brain.evaluation.harness import run_tasks
from brain.evaluation.retriever import ReplayRetriever
from brain.evaluation.run_record import RecordedQuery, RecordedRun
from brain.evaluation.scorecard import score
from brain.evaluation.tasks import load_tasks

pytestmark = pytest.mark.anyio
ROOT = Path(__file__).resolve().parents[2] / "evaluation"


def test_examples_load_and_are_synthetic() -> None:
    tasks = load_tasks(ROOT / "examples")
    assert [t.id for t in tasks.tasks] == ["example-fix-timeout", "example-plan-rollout"]
    assert tasks.corpus == "synthetic-example"
    assert all(t.origin == "synthetic" for t in tasks.tasks)


def test_examples_score_pass_on_retrieval_with_a_handwritten_run() -> None:
    tasks = load_tasks(ROOT / "examples")
    recorded = []
    for task in tasks.tasks:
        links = tuple(e.link for e in task.essential)
        recorded += [RecordedQuery(task.id, i, links, 10, False) for i in range(len(task.queries))]
    run = RecordedRun(tasks.corpus, tasks.digest, tuple(recorded))
    card = score(tasks, run, suite_disclosures=0)
    assert card.retrieval.passed
    assert card.retrieval.found == card.retrieval.total == 4
    assert card.verdict == "not judged"  # synthetic: never judged (M11-6)


async def test_examples_replay_through_the_harness() -> None:
    tasks = load_tasks(ROOT / "examples")
    run = RecordedRun(
        tasks.corpus,
        tasks.digest,
        tuple(
            RecordedQuery(t.id, i, tuple(e.link for e in t.essential), 1, False)
            for t in tasks.tasks
            for i in range(len(t.queries))
        ),
    )
    again = await run_tasks(tasks, ReplayRetriever(run))
    assert [q.links for q in again.queries] == [q.links for q in run.queries]


def test_nothing_under_evaluation_names_a_foreign_host() -> None:
    hosts = re.compile(r"https?://([A-Za-z0-9.-]+)")
    public = ROOT / "public"
    for path in ROOT.rglob("*"):
        if path.is_file():
            # The public corpus (M11-2) is other people's texts, which name the hosts they name.
            # What its results can cite, the manifest, is held to the rule below.
            if path.is_relative_to(public) and path != public / "manifest.toml":
                continue
            text = path.read_text(encoding="utf-8")
            made_up = path.is_relative_to(ROOT / "synthetic") or path.is_relative_to(public)
            if path.is_relative_to(ROOT / "synthetic"):
                # The synthetic corpus cites what its fake systems serve: the reserved ``.test``
                # domain and the invented organisation of the GitHub fake.
                text = text.replace("https://github.com/synthetic-org/", "")
            if path.is_relative_to(public):
                text = text.replace("https://github.com/apache/", "")  # the recorded organisation
            for host in hosts.findall(text):
                reserved = made_up and host.endswith(".example.test")
                assert reserved or host == "example.org" or host.endswith(".example.org"), path.name
