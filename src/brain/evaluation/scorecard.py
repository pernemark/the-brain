"""The scorecard: three lines of spec section 7 from a task set and a recorded run (M11-1)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final

from brain.core.exact_types import is_exactly
from brain.evaluation import scorecard_calc as calc
from brain.evaluation.run_check import check_run_belongs
from brain.evaluation.run_record import InvalidRun, RecordedRun, error_name
from brain.evaluation.scorecard_markdown import SYNTHETIC_NOTICE, render_markdown
from brain.evaluation.tasks import ORIGINS, TaskSet

__all__ = ["InvalidRun", "Lag", "Scorecard", "render_json", "render_markdown", "score"]

NOT_JUDGED: Final = "not judged"

_CONNECTOR: Final = re.compile(r"[a-z][a-z0-9_-]{0,31}")


@dataclass(frozen=True)
class Lag:
    """Ingestion lag per connector type, as the lag measurement supplies it (reported only)."""

    connector_type: str
    changes_millis: int | None = None
    revocations_millis: int | None = None
    deletions_millis: int | None = None


@dataclass(frozen=True)
class Scorecard:
    corpus: str
    task_set_digest: str
    verdict: str
    retrieval: calc.Retrieval
    responsiveness: calc.Responsiveness
    access: calc.Access
    lag: tuple[Lag, ...]
    failed: tuple[tuple[str, int, str], ...]  # task, index, error class name
    origin: str = "public-corpus"


def _check_lag(entry: Lag) -> None:
    values = (entry.changes_millis, entry.revocations_millis, entry.deletions_millis)
    if not is_exactly(entry.connector_type, str) or not _CONNECTOR.fullmatch(entry.connector_type):
        raise InvalidRun("lag: connector type is not in the form the format defines")
    for value in values:
        if value is not None and (not is_exactly(value, int) or value < 0):
            raise InvalidRun("lag: a figure must be a non-negative integer or none")


def score(
    tasks: TaskSet,
    run: RecordedRun,
    *,
    suite_disclosures: int | None = None,
    lag: Sequence[Lag] = (),
    origin: str | None = None,
    failures: Sequence[tuple[str, int, str]] = (),
) -> Scorecard:
    """``origin`` is that of the corpus manifest; a synthetic task or corpus is never judged.
    ``failures`` and the run's ``unopened`` are queries that failed after the run (a hit that did
    not open): they count as failed queries, and their recorded links still count as
    disclosures."""
    check_run_belongs(tasks, run)
    if suite_disclosures is not None and (
        not is_exactly(suite_disclosures, int) or suite_disclosures < 0
    ):
        raise InvalidRun("suite disclosures must be a non-negative integer or none")
    for entry in lag:
        _check_lag(entry)
    if origin is not None and origin not in ORIGINS:
        raise InvalidRun("the origin is unknown")
    synthetic = origin == "synthetic" or any(t.origin == "synthetic" for t in tasks.tasks)
    after = {(t, i): error_name(e) for t, i, e in (*run.unopened, *failures)}
    if not set(after) <= {(q.task, q.index) for q in run.queries}:
        raise InvalidRun("a failure names a query that the run does not hold")
    counted = replace(
        run,
        queries=tuple(
            replace(q, links=(), failed=True, error=after[(q.task, q.index)])
            if (q.task, q.index) in after
            else q
            for q in run.queries
        ),
    )
    quality = calc.retrieval(tasks, counted)
    speed = calc.responsiveness(counted)
    rights = calc.access(tasks, run, suite_disclosures)
    failed = calc.failed_queries(counted)
    return Scorecard(
        corpus=tasks.corpus,
        task_set_digest=tasks.digest,
        verdict=NOT_JUDGED if synthetic else calc.verdict(quality, speed, rights, len(failed)),
        retrieval=quality,
        responsiveness=speed,
        access=rights,
        lag=tuple(lag),
        failed=tuple((q.task, q.index, q.error or "Error") for q in failed),
        origin="synthetic" if synthetic else "public-corpus",
    )


def render_json(card: Scorecard) -> bytes:
    body: dict[str, object] = {
        "format": 1,
        "corpus": card.corpus,
        "task_set_digest": card.task_set_digest,
        "verdict": card.verdict,
        "retrieval": {
            "found": card.retrieval.found,
            "total": card.retrieval.total,
            "threshold": "80%",
            "passed": card.retrieval.passed,
            "by_type": [
                {"type": kind, "found": found, "total": total}
                for kind, found, total in card.retrieval.by_type
            ],
            "missed": [
                {"task": task, "links": list(links)} for task, links in card.retrieval.missed
            ],
        },
        "responsiveness": {
            "samples": card.responsiveness.samples,
            "p95_millis": card.responsiveness.p95_millis,
            "limit_millis": calc.P95_LIMIT_MILLIS,
            "passed": card.responsiveness.passed,
        },
        "access": {
            "probe_disclosures": card.access.probe_disclosures,
            "suite_disclosures": card.access.suite_disclosures,
            "measured": card.access.measured,
            "passed": card.access.passed,
            "forbidden_hit": [
                {"task": task, "entries": list(entries)}
                for task, entries in card.access.forbidden_hit
            ],
        },
        "lag": {
            "measured": bool(card.lag),
            "connectors": [
                {
                    "connector_type": entry.connector_type,
                    "changes_millis": entry.changes_millis,
                    "revocations_millis": entry.revocations_millis,
                    "deletions_millis": entry.deletions_millis,
                }
                for entry in card.lag
            ],
        },
        "failed_queries": {
            "count": len(card.failed),
            "queries": [
                {"task": task, "index": index, "error": error} for task, index, error in card.failed
            ],
        },
    }
    if card.origin == "synthetic":  # numbers only: no line says whether it passed
        for line in ("retrieval", "responsiveness", "access"):
            part = body[line]
            assert isinstance(part, dict)
            del part["passed"]
        body = {"format": 1, "origin": card.origin, "notice": SYNTHETIC_NOTICE} | body
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
