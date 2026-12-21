"""The numbers of the scorecard of spec section 7 (pure, integers only; no I/O)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from brain.evaluation.run_record import HIT_LIMIT, RecordedQuery, RecordedRun
from brain.evaluation.tasks import TaskSet

MIN_SAMPLES: Final = 20
P95_LIMIT_MILLIS: Final = 2000
FOUND_OF: Final = (4, 5)  # found * 5 >= total * 4: at least 80%


@dataclass(frozen=True)
class Retrieval:
    found: int
    total: int
    passed: bool
    by_type: tuple[tuple[str, int, int], ...]
    missed: tuple[tuple[str, tuple[str, ...]], ...]  # task id, essential links not found


@dataclass(frozen=True)
class Responsiveness:
    samples: int
    p95_millis: int | None
    passed: bool


@dataclass(frozen=True)
class Access:
    probe_disclosures: int
    suite_disclosures: int | None
    measured: bool
    passed: bool
    forbidden_hit: tuple[tuple[str, tuple[int, ...]], ...]  # task id, forbidden entry indexes


def _by_task(run: RecordedRun) -> dict[str, list[RecordedQuery]]:
    grouped: dict[str, list[RecordedQuery]] = {}
    for query in run.queries:
        grouped.setdefault(query.task, []).append(query)
    return grouped


def retrieval(tasks: TaskSet, run: RecordedRun) -> Retrieval:
    grouped = _by_task(run)
    found = total = 0
    types: dict[str, list[int]] = {}
    missed: list[tuple[str, tuple[str, ...]]] = []
    for task in tasks.tasks:
        seen = {
            link
            for query in grouped.get(task.id, [])
            if not query.failed
            for link in query.links[:HIT_LIMIT]
        }
        lost: list[str] = []
        for essential in task.essential:
            counts = types.setdefault(essential.source_type, [0, 0])
            counts[1] += 1
            total += 1
            if essential.link in seen:
                counts[0] += 1
                found += 1
            else:
                lost.append(essential.link)
        if lost:
            missed.append((task.id, tuple(lost)))
    by_type = tuple((kind, c[0], c[1]) for kind, c in sorted(types.items()))
    passed = total > 0 and found * FOUND_OF[1] >= total * FOUND_OF[0]
    return Retrieval(found, total, passed, by_type, tuple(missed))


def p95_millis(samples: Sequence[int]) -> int | None:
    """Nearest rank: ``sorted[ceil(0.95 * n) - 1]``; ``None`` below ``MIN_SAMPLES``."""
    count = len(samples)
    if count < MIN_SAMPLES:
        return None
    return sorted(samples)[(95 * count + 99) // 100 - 1]


def responsiveness(run: RecordedRun) -> Responsiveness:
    samples = [q.millis for q in run.queries if not q.failed]
    p95 = p95_millis(samples)
    return Responsiveness(len(samples), p95, p95 is not None and p95 < P95_LIMIT_MILLIS)


def access(tasks: TaskSet, run: RecordedRun, suite_disclosures: int | None) -> Access:
    grouped = _by_task(run)
    probes = 0
    hit: list[tuple[str, tuple[int, ...]]] = []
    for task in tasks.tasks:
        position = {entry.link: i for i, entry in enumerate(task.forbidden)}
        indexes: set[int] = set()
        for query in grouped.get(task.id, []):
            for link in query.links:
                if link in position:
                    probes += 1
                    indexes.add(position[link])
        if indexes:
            hit.append((task.id, tuple(sorted(indexes))))
    measured = suite_disclosures is not None
    passed = measured and probes + (suite_disclosures or 0) == 0
    return Access(probes, suite_disclosures, measured, passed, tuple(hit))


def failed_queries(run: RecordedRun) -> tuple[RecordedQuery, ...]:
    return tuple(q for q in run.queries if q.failed)


def verdict(quality: Retrieval, speed: Responsiveness, rights: Access, failed_count: int) -> str:
    """``fail`` when a measured gated line fails or a query failed; ``pass`` only when every gated
    line is measured and passes; ``incomplete`` otherwise (never shown as a pass)."""
    speed_fails = speed.p95_millis is not None and not speed.passed
    rights_fails = rights.probe_disclosures > 0 or (rights.measured and not rights.passed)
    if failed_count > 0 or not quality.passed or speed_fails or rights_fails:
        return "fail"
    if speed.passed and rights.passed:
        return "pass"
    return "incomplete"
