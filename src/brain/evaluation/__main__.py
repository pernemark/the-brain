"""``python -m brain.evaluation TASKS CONFIG OUT_DIR``: the tasks against a running read API.

It writes into ``OUT_DIR`` the recorded run, the scorecard (JSON and Markdown) and the queries with
a hit that did not open (``unopened.json``, always, so that a run can be scored again). Exit 0 when
a scorecard was written, 1 when a query could not be run (the scorecard names it), 2 on a usage,
task, configuration or corpus error. It gives no exit code for good or bad results. Every message
is fixed text: never an exception's text, the address or a token.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Sequence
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

OUTPUTS = ("run.json", "scorecard.json", "scorecard.md", "unopened.json")


def _say(message: str) -> None:
    print(message, file=sys.stderr)


def _dump_unopened(unopened: Sequence[tuple[str, int, str]]) -> bytes:
    queries = [{"task": task, "index": index, "error": error} for task, index, error in unopened]
    return json.dumps({"format": 1, "queries": queries}, separators=(",", ":")).encode("utf-8")


async def _evaluate(tasks: TaskSet, config: Config, manifest: Manifest, out: Path) -> int:
    retriever = HttpRetriever(config.address, config.tokens)
    try:
        run = await run_tasks(tasks, retriever)
        check_corpus(manifest, tasks, run)
        unopened = await retriever.check_hits()
    finally:
        await retriever.aclose()
    card = score(tasks, run, origin=manifest.origin, failures=unopened)
    bodies = (
        dump_run(run),
        render_json(card),
        render_markdown(card).encode("utf-8"),
        _dump_unopened(unopened),
    )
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
