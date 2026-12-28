"""The Markdown summary of a scorecard: the verdict first, one table per line of section 7."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from brain.evaluation import scorecard_calc as calc

if TYPE_CHECKING:
    from brain.evaluation.scorecard import Scorecard


SYNTHETIC_NOTICE: Final = (
    "Synthetic corpus: shows that the parts work together, and nothing about quality on real text."
)


def _word(judged: bool, measured: bool, passed: bool) -> str:
    if not judged:
        return "not judged"
    return ("pass" if passed else "fail") if measured else "not measured"


def _access(judged: bool, rights: calc.Access) -> str:
    if judged and rights.probe_disclosures > 0:
        return "fail"
    return _word(judged, rights.measured, rights.passed)


def _millis(value: int | None) -> str:
    return "not measured" if value is None else f"{value} ms"


def render_markdown(card: Scorecard) -> str:
    quality, speed, rights = card.retrieval, card.responsiveness, card.access
    judged = card.origin != "synthetic"
    lines = [
        f"# Scorecard: {card.verdict}",
        "",
        f"Corpus `{card.corpus}`, task set `{card.task_set_digest}`.",
        "",
        *([] if judged else [SYNTHETIC_NOTICE, ""]),
        "## Retrieval quality",
        "",
        "| Source type | Found | Essential |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {kind} | {found} | {total} |" for kind, found, total in quality.by_type]
    lines += [
        f"| all | {quality.found} | {quality.total} |",
        "",
        f"Threshold 80%: {_word(judged, True, quality.passed)}.",
    ]
    for task, links in quality.missed:
        lines += ["", f"Missed in `{task}`:"] + [f"- {link}" for link in links]
    lines += [
        "",
        "## Responsiveness",
        "",
        "| Samples | Warm p95 | Limit | Result |",
        "| --- | --- | --- | --- |",
        f"| {speed.samples} | {_millis(speed.p95_millis)} | {calc.P95_LIMIT_MILLIS} ms "
        f"| {_word(judged, speed.p95_millis is not None, speed.passed)} |",
        "",
        "## Access",
        "",
        "| Probe disclosures | Leak suite disclosures | Result |",
        "| --- | --- | --- |",
        f"| {rights.probe_disclosures} | "
        f"{'not measured' if rights.suite_disclosures is None else rights.suite_disclosures} "
        f"| {_access(judged, rights)} |",
        "",
        "## Ingestion lag (reported, not gated)",
        "",
    ]
    if card.lag:
        lines += ["| Connector | Changes | Revocations | Deletions |", "| --- | --- | --- | --- |"]
        lines += [
            f"| {e.connector_type} | {_millis(e.changes_millis)} | {_millis(e.revocations_millis)} "
            f"| {_millis(e.deletions_millis)} |"
            for e in card.lag
        ]
    else:
        lines.append("not measured")
    lines += ["", "## Failed queries", ""]
    if card.failed:
        lines += [f"- `{task}` query {index}: {error}" for task, index, error in card.failed]
    else:
        lines.append("none")
    return "\n".join(lines) + "\n"
