"""The Markdown summary of an embedding report (integers only; percentages are floor division)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from brain.evaluation import embedding_calc as figures
from brain.evaluation.embedding_set import LANGUAGES

if TYPE_CHECKING:
    from brain.evaluation.embedding_report import EmbeddingReport

__all__ = ["render_markdown"]


def _figure(hits: int, pairs: int) -> str:
    return f"{hits}/{pairs} ({hits * 100 // pairs}%)" if pairs else "-"


def _cell_table(report: EmbeddingReport) -> list[str]:
    asked = [
        language
        for language in LANGUAGES
        if any(c.query_language == language for c in report.cells)
    ]
    held = [
        language
        for language in LANGUAGES
        if any(c.document_language == language for c in report.cells)
    ]
    by_pair = {(c.query_language, c.document_language): c for c in report.cells}
    lines = [
        "| query language \\ document language | " + " | ".join(held) + " |",
        "|---|" + "---|" * len(held),
    ]
    for query_language in asked:
        row = []
        for document_language in held:
            cell = by_pair.get((query_language, document_language))
            row.append(_figure(cell.at_10, cell.pairs) if cell else "-")
        lines.append(f"| {query_language} | " + " | ".join(row) + " |")
    return lines


def _total_row(label: str, total: figures.Total) -> str:
    return (
        f"| {label} | {total.pairs} | {_figure(total.at_1, total.pairs)} | "
        f"{_figure(total.at_3, total.pairs)} | {_figure(total.at_10, total.pairs)} |"
    )


def render_markdown(report: EmbeddingReport) -> str:
    space = dict(report.space)
    speed = report.responsiveness.p95_millis
    lines = [
        "# Embedding evaluation",
        "",
        f"Space: model `{space['model']}`, version `{space['version']}`, "
        f"dimension {space['dimension']}, key `{space['key']}`.",
        "",
        "This report is not gated: it gives counts and no verdict.",
        "",
        f"Corpus `{report.corpus}` ({report.origin}), set `{report.set_digest}`.",
        "",
        "## Hits at 10 per query language and document language",
        "",
        *_cell_table(report),
        "",
        "## Totals",
        "",
        "| group | pairs | at 1 | at 3 | at 10 |",
        "|---|---|---|---|---|",
        *(_total_row(language, total) for language, total in report.by_query_language),
        _total_row("monolingual", report.monolingual),
        _total_row("cross-lingual", report.cross_lingual),
        "",
        f"Essential sources found in the first ten hits: {report.retrieval.found} of "
        f"{report.retrieval.total}; the 80% figure is "
        f"{'met' if report.retrieval.passed else 'not met'} (for information only).",
        "",
        f"p95 per query: {'not measured' if speed is None else f'{speed} ms'} "
        f"(query time-out {report.query_timeout_millis} ms; reported only).",
        "",
        f"Failed queries: {len(report.failed)}.",
        *(f"- `{task}` query {index}: {error}" for task, index, error in report.failed),
        "",
    ]
    return "\n".join(lines)
