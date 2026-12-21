"""``python -m brain.evaluation.embedding_main SET_DIR OUT_DIR``: evaluate the configured model.

The one module of the package that reads settings and builds the HTTP adapter. Exit 0 when no
query failed, 1 when one did, 2 on a usage, set, configuration or aborted-run error. Every
message is fixed text: never an exception's text, the endpoint, a prefix or a credential name.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from brain.config import Settings
from brain.core.embeddings import EmbeddingsConfigError
from brain.core.http_embedder import HttpEmbedder
from brain.evaluation.embedding_report import render_json, render_markdown
from brain.evaluation.embedding_retriever import EvaluationAborted
from brain.evaluation.embedding_run import evaluate_embeddings
from brain.evaluation.embedding_set import EmbeddingSet, InvalidEmbeddingSet, load_embedding_set
from brain.evaluation.run_record import dump_run
from brain.evaluation.task_fields import InvalidTask

__all__ = ["main"]

OUTPUTS = ("run.json", "embeddings.json", "embeddings.md")


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _settings() -> Settings | None:
    try:
        return Settings()
    except ValidationError:
        return None  # its text can repeat input values: never printed, chained or logged


def _set_of(directory: Path) -> EmbeddingSet | None:
    try:
        return load_embedding_set(directory)
    except (InvalidEmbeddingSet, InvalidTask):
        return None


def _embedder(settings: Settings) -> HttpEmbedder | None:
    try:
        return HttpEmbedder(settings)
    except EmbeddingsConfigError:
        return None


async def _evaluate(embedding_set: EmbeddingSet, embedder: HttpEmbedder, out: Path) -> int:
    try:
        run, report = await evaluate_embeddings(embedding_set, embedder)
    except EvaluationAborted as aborted:
        _say(f"the evaluation stopped: the embeddings service failed ({aborted.reason})")
        return 2
    except InvalidEmbeddingSet:
        _say("the evaluation stopped: a document is longer than the embedder accepts")
        return 2
    finally:
        await embedder.aclose()
    bodies = (dump_run(run), render_json(report), render_markdown(report).encode("utf-8"))
    try:
        for name, body in zip(OUTPUTS, bodies, strict=True):
            with (out / name).open("xb") as handle:
                handle.write(body)
    except OSError:
        _say("an output file could not be created")
        return 2
    print(f"wrote {', '.join(OUTPUTS)}; failed queries: {len(report.failed)}")
    return 1 if report.failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        _say("usage: python -m brain.evaluation.embedding_main SET_DIR OUT_DIR")
        return 2
    set_dir, out_dir = Path(args[0]), Path(args[1])
    if not out_dir.is_dir() or any(
        (out_dir / name).exists() or (out_dir / name).is_symlink() for name in OUTPUTS
    ):
        _say("OUT_DIR must be an existing directory without the output files")
        return 2
    embedding_set = _set_of(set_dir)
    if embedding_set is None:
        _say("the evaluation set is not valid")
        return 2
    settings = _settings()
    if settings is None:
        _say("the embeddings settings are not valid")
        return 2
    if settings.embeddings_endpoint is None:
        _say("no embeddings endpoint is configured")
        return 2
    embedder = _embedder(settings)
    if embedder is None:
        _say("the embeddings settings are not usable")
        return 2
    return asyncio.run(_evaluate(embedding_set, embedder, out_dir))


if __name__ == "__main__":
    sys.exit(main())
