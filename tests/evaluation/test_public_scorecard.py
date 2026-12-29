"""M11-4 decision 1: the tasks of M11-3 over the whole public corpus, by the command itself, and the
ingestion lag after them. The recorded run is left in ``SCORECARD_RUN_DIR`` (CI) or ``tmp_path``.

It is red when the run could not be made and says nothing about the result: the job ``scorecard``
(``scripts/dev/scorecard_gate.py``) judges it. Real PostgreSQL, object store, OpenSearch, Zoekt and
Tika; no network.
"""

from __future__ import annotations

import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest

from brain.evaluation import __main__ as command
from brain.evaluation.run_record import load_run
from brain.evaluation.tasks import load_tasks
from tests.evaluation import public_lag
from tests.evaluation.public_fakes import CORPUS
from tests.evaluation.public_world import public_world

pytestmark = pytest.mark.anyio

TASKS = CORPUS.parent / "tasks"
LAG_REASONS = [public_lag.NO_PUBLIC_RIGHT]


async def test_the_tasks_run_over_the_public_corpus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = Path(os.environ.get("SCORECARD_RUN_DIR") or tmp_path / "out")
    out.mkdir(parents=True, exist_ok=True)
    tasks = load_tasks(TASKS)
    async with public_world(monkeypatch) as world:
        await world.sync("web", "files", "github", "confluence", "jira")
        for caller, token in world.tokens.items():
            (tmp_path / f"{caller}-token").write_text(token, encoding="ascii")
        config = tmp_path / "scorecard.toml"
        lines = ["format = 1", f'address = "{world.address}"']
        lines += [f'manifest = "{CORPUS / "manifest.toml"}"', "[tokens]"]
        lines += [f'{caller} = "{caller}-token"' for caller in world.tokens]
        config.write_text("\n".join(lines) + "\n", encoding="utf-8")
        # In a thread of its own: the command has its own event loop and asks this one's server.
        code = await asyncio.to_thread(command.main, [str(TASKS), str(config), str(out)])
        assert code in (0, 1)
        run = load_run((out / "run.json").read_bytes())
        assert len(run.queries) == sum(len(task.queries) for task in tasks.tasks)
        assert all((out / name).is_file() for name in command.OUTPUTS)

        lag = await public_lag.measure(world)  # after the tasks: it touches no answer of theirs

    body = {"format": 1, "connectors": [asdict(one) for one in lag], "reasons": LAG_REASONS}
    (out / "lag.json").write_text(json.dumps(body), encoding="utf-8")
