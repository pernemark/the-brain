"""M11-5 criteria 6 and 9: the synthetic set and its run with the fake. Synthetic data only."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from brain.evaluation import embedding_calc as calc
from brain.evaluation.embedding_report import render_json
from brain.evaluation.embedding_run import evaluate_embeddings
from brain.evaluation.embedding_set import EmbeddingSet, load_embedding_set
from brain.evaluation.run_record import RecordedQuery, RecordedRun
from brain.evaluation.scorecard_calc import MIN_SAMPLES
from brain.testing.fake_embedder import FakeEmbedder

ROOT = Path(__file__).resolve().parents[2] / "evaluation" / "embeddings"
SET = ROOT / "synthetic-nordic"
GOLDEN = Path(__file__).parent / "data" / "embedding-synthetic-fake.json"
NORDIC = ("sv", "nb", "da", "fi")


def blank_run(loaded: EmbeddingSet) -> RecordedRun:
    queries = tuple(
        RecordedQuery(t.id, i, (), 1, False)
        for t in loaded.tasks.tasks
        for i in range(len(t.queries))
    )
    return RecordedRun(loaded.corpus, loaded.tasks.digest, queries)


def test_the_set_meets_the_counts() -> None:
    loaded = load_embedding_set(SET)
    found = {
        (c.query_language, c.document_language): c.pairs
        for c in calc.cells(loaded, blank_run(loaded))
    }
    for language in ("en", *NORDIC):
        assert sum(1 for d in loaded.documents if d.language == language) >= 8
    assert found[("en", "en")] >= 6
    for language in NORDIC:
        assert found[(language, language)] >= 6
        assert found[("en", language)] >= 3
        assert found[(language, "en")] >= 3
    assert len(loaded.query_languages) >= 54
    assert len(loaded.query_languages) >= MIN_SAMPLES


def test_every_host_is_example_org_and_every_file_says_synthetic() -> None:
    loaded = load_embedding_set(SET)
    for document in loaded.documents:
        host = urlsplit(document.link).hostname or ""
        assert host == "example.org" or host.endswith(".example.org")
    for task in loaded.tasks.tasks:
        for essential in task.essential:
            assert (urlsplit(essential.link).hostname or "").endswith("example.org")
    files = [SET / "set.toml", *sorted((SET / "tasks").glob("*.toml"))]
    for path in files:
        assert "SYNTHETIC" in path.read_text(encoding="utf-8").splitlines()[0], path.name
    assert "synthetic" in (ROOT / "README.md").read_text(encoding="utf-8").lower()


def test_hard_cases_are_named_in_notes() -> None:
    notes = " ".join(
        e.note or "" for t in load_embedding_set(SET).tasks.tasks for e in t.essential
    ).lower()
    for word in ("false friend", "compound", "inflection", "spelling", "shares no word"):
        assert word in notes


def test_no_file_names_a_vendor_or_a_host_other_than_example_org() -> None:
    for path in ROOT.rglob("*"):
        if path.is_file():
            for host in re.findall(r"https?://([A-Za-z0-9.-]+)", path.read_text(encoding="utf-8")):
                assert host == "example.org" or host.endswith(".example.org"), path.name


@pytest.mark.anyio
async def test_the_fake_evaluates_to_the_golden_report() -> None:
    """SYNTHETIC: the fake's lexical figures. They claim nothing about any model."""
    ticks = iter(range(10**6))
    run, report = await evaluate_embeddings(
        load_embedding_set(SET), FakeEmbedder(dimension=256), clock=lambda: next(ticks) / 1000.0
    )
    assert not any(q.failed for q in run.queries)
    assert render_json(report) == GOLDEN.read_bytes()
