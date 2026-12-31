"""The shipped example tasks (M11-1 criterion 7)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from brain.evaluation.command_config import load_manifest
from brain.evaluation.harness import run_tasks
from brain.evaluation.retriever import ReplayRetriever
from brain.evaluation.run_record import RecordedQuery, RecordedRun
from brain.evaluation.scorecard import score
from brain.evaluation.tasks import load_tasks
from tests.evaluation.public_fakes import CORPUS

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


# The public corpus (M11-2): the directories of other people's texts, which name the hosts they
# name, and the hosts that our own files beside them may name.
RECORDED = ("confluence", "files", "github", "jira", "web")
SOURCE_HOSTS = {
    "creativecommons.org",
    "cwiki.apache.org",
    "github.com",
    "lists.apache.org",
    "publications.europa.eu",
    "www.efta.int",
}


def _foreign(root: Path) -> list[str]:
    hosts = re.compile(r"https?://([A-Za-z0-9.-]+)")
    public = root / "public"
    found = []
    for path in root.rglob("*"):
        if not path.is_file() or any(path.is_relative_to(public / name) for name in RECORDED):
            continue
        text = path.read_text(encoding="utf-8")
        allowed: set[str] = set()
        if path.is_relative_to(root / "synthetic"):
            # The synthetic corpus cites what its fake systems serve: the reserved ``.test``
            # domain and the invented organisation of the GitHub fake.
            text = text.replace("https://github.com/synthetic-org/", "")
        elif path == public / "manifest.toml":
            text = text.replace("https://github.com/apache/", "")  # the recorded organisation
        elif path.is_relative_to(public):
            allowed = SOURCE_HOSTS
        elif path.is_relative_to(root / "tasks"):
            # A task cites the public corpus: only a link of its manifest, whole, is excused.
            for link in load_manifest(CORPUS / "manifest.toml").links:
                text = text.replace(f'"{link}"', '""')
        made_up = path.is_relative_to(root / "synthetic") or path == public / "manifest.toml"
        for host in hosts.findall(text):
            reserved = made_up and host.endswith(".example.test")
            example = host == "example.org" or host.endswith(".example.org")
            if not (reserved or example or host in allowed):
                found.append(f"{path.name}: {host}")
    return found


def test_nothing_under_evaluation_names_a_foreign_host() -> None:
    assert _foreign(ROOT) == []


@pytest.mark.parametrize("name", ["README.md", "access.toml", "SOURCES.toml", "manifest.toml"])
def test_a_foreign_host_in_our_own_file_of_the_corpus_is_found(tmp_path: Path, name: str) -> None:
    (tmp_path / "public").mkdir()
    (tmp_path / "public" / name).write_text("see https://wiki.corp.test/x", encoding="utf-8")
    assert _foreign(tmp_path) == [f"{name}: wiki.corp.test"]


@pytest.mark.parametrize(
    "link",
    [
        "https://wiki.corp.test/x",
        "https://jira.example.test/jira/browse/OTHER-1",
        "https://docs.example.test/zz/other",  # a host of the manifest, not a link of it
    ],
)
def test_a_link_of_a_task_that_the_corpus_does_not_hold_is_found(tmp_path: Path, link: str) -> None:
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "public-01.toml").write_text(f'link = "{link}"', encoding="utf-8")
    assert _foreign(tmp_path)
