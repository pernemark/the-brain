"""``python -m brain.evaluation TASKS CONFIG OUT_DIR``: the tasks against a running read API.

It writes the recorded run and the scorecard (JSON and Markdown) into ``OUT_DIR``. Exit 0 when a
scorecard was written, 1 when a query could not be run (the scorecard names it), 2 on a usage,
task, configuration or corpus error. It gives no exit code for good or bad results. Every message
is fixed text: never an exception's text, the address or a token.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from brain.evaluation.command_config import (
    Config,
    InvalidConfig,
    Manifest,
    check_corpus,
    load_config,
    load_manifest,
)
from brain.evaluation.harness import run_tasks
from brain.evaluation.http_retriever import HttpRetriever
from brain.evaluation.run_record import dump_run
from brain.evaluation.scorecard import render_json, render_markdown, score
from brain.evaluation.task_fields import InvalidTask
from brain.evaluation.tasks import TaskSet, load_tasks

__all__ = ["main"]

OUTPUTS = ("run.json", "scorecard.json", "scorecard.md")


def _say(message: str) -> None:
    print(message, file=sys.stderr)


async def _evaluate(tasks: TaskSet, config: Config, manifest: Manifest, out: Path) -> int:
    retriever = HttpRetriever(config.address, config.tokens)
    try:
        run = await run_tasks(tasks, retriever)
        check_corpus(manifest, tasks, run)
        unopened = await retriever.check_hits()
    finally:
        await retriever.aclose()
    card = score(tasks, run, origin=manifest.origin, failures=unopened)
    run = replace(run, unopened=tuple(unopened))  # so that run.json scores the same again
    bodies = (dump_run(run), render_json(card), render_markdown(card).encode("utf-8"))
    try:
        for name, body in zip(OUTPUTS, bodies, strict=True):
            with (out / name).open("xb") as handle:
                handle.write(body)
    except OSError:
        _say("an output file could not be created")
        return 2
    print(f"wrote {', '.join(OUTPUTS)}; failed queries: {len(card.failed)}")
    return 1 if card.failed else 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 3:
        _say("usage: python -m brain.evaluation TASKS CONFIG OUT_DIR")
        return 2
    task_dir, config_file, out = (Path(arg) for arg in args)
    if not out.is_dir() or any((out / n).exists() or (out / n).is_symlink() for n in OUTPUTS):
        _say("OUT_DIR must be an existing directory without the output files")
        return 2
    try:
        tasks = load_tasks(task_dir)
        config = load_config(config_file)
        manifest = load_manifest(config.manifest)
        check_corpus(manifest, tasks)
        if not {task.caller for task in tasks.tasks} <= set(config.tokens):
            raise InvalidConfig("a caller of the tasks has no token file")
        return asyncio.run(_evaluate(tasks, config, manifest, out))
    except (InvalidTask, InvalidConfig) as refused:
        _say(str(refused))
        return 2


if __name__ == "__main__":
    sys.exit(main())
