"""The scorecard: three lines of spec section 7 from a task set and a recorded run (M11-1)."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.core.exact_types import is_exactly
from brain.evaluation import scorecard_calc as calc
from brain.evaluation.run_record import RUN_FORMAT, InvalidRun, RecordedRun
from brain.evaluation.scorecard_markdown import render_markdown
from brain.evaluation.tasks import TaskSet

__all__ = ["InvalidRun", "Lag", "Scorecard", "render_json", "render_markdown", "score"]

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
) -> Scorecard:
    expected = [(t.id, i) for t in tasks.tasks for i in range(len(t.queries))]
    if (
        run.format != RUN_FORMAT
        or run.task_set_digest != tasks.digest
        or run.corpus != tasks.corpus
        or [(q.task, q.index) for q in run.queries] != expected
    ):
        raise InvalidRun("the recorded run does not belong to this task set")
    if suite_disclosures is not None and (
        not is_exactly(suite_disclosures, int) or suite_disclosures < 0
    ):
        raise InvalidRun("suite disclosures must be a non-negative integer or none")
    for entry in lag:
        _check_lag(entry)
    quality = calc.retrieval(tasks, run)
    speed = calc.responsiveness(run)
    rights = calc.access(tasks, run, suite_disclosures)
    failed = calc.failed_queries(run)
    return Scorecard(
        corpus=tasks.corpus,
        task_set_digest=tasks.digest,
        verdict=calc.verdict(quality, speed, rights, len(failed)),
        retrieval=quality,
        responsiveness=speed,
        access=rights,
        lag=tuple(lag),
        failed=tuple((q.task, q.index, q.error or "Error") for q in failed),
    )


def render_json(card: Scorecard) -> bytes:
    body = {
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
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
