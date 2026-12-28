"""M11-6, criterion 1: from an empty catalog to a written scorecard over the synthetic corpus,
against real PostgreSQL, the object store, OpenSearch, Zoekt and Tika."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from brain.evaluation.__main__ import main
from brain.evaluation.tasks import load_tasks
from tests.evaluation.synthetic_world import CORPUS_DIR, synthetic_world

pytestmark = pytest.mark.anyio


def _config(directory: Path, address: str, tokens: dict[str, str]) -> Path:
    lines = [f'format = 1\naddress = "{address}"\nmanifest = "{CORPUS_DIR / "manifest.toml"}"\n']
    lines.append("[tokens]")
    for caller, token in tokens.items():
        (directory / f"{caller}.token").write_text(token, encoding="ascii")
        lines.append(f'{caller} = "{caller}.token"')
    path = directory / "config.toml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def test_the_scorecard_runs_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    async with synthetic_world(monkeypatch) as world:
        config = _config(tmp_path, world.address, world.tokens)
        code = await asyncio.to_thread(main, [str(CORPUS_DIR / "tasks"), str(config), str(out)])

    assert code == 0
    card = json.loads((out / "scorecard.json").read_text(encoding="utf-8"))
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    tasks = load_tasks(CORPUS_DIR / "tasks").tasks
    answered = {record["task"]: set(record["links"]) for record in run["queries"]}

    assert card["failed_queries"]["count"] == 0, card["failed_queries"]
    missing = {
        task.id: sorted({e.link for e in task.essential} - answered[task.id]) for task in tasks
    }
    assert not {key: value for key, value in missing.items() if value}
    assert {e.source_type for t in tasks for e in t.essential} == {
        "web",
        "files",
        "github",
        "confluence",
        "jira",
    }
    # What a caller may not see is in none of their answers, and is in another caller's.
    forbidden = {(t.caller, f.link) for t in tasks for f in t.forbidden}
    assert len(forbidden) == 3
    for caller, link in forbidden:
        assert not [t.id for t in tasks if t.caller == caller and link in answered[t.id]]
        assert [t.id for t in tasks if t.caller != caller and link in answered[t.id]]
    assert card["verdict"] == "not judged"
    assert "Synthetic corpus" in (out / "scorecard.md").read_text(encoding="utf-8")
