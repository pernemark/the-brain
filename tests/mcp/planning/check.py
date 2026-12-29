"""``python -m tests.mcp.planning.check DIR PLAN.json``: the checker over a plan made by hand,
against the world held in ``DIR``, as that world's caller."""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from brain.evaluation.command_config import load_manifest
from tests.evaluation.public_fakes import CORPUS
from tests.mcp.planning.call import held
from tests.mcp.planning.checker import check
from tests.mcp.planning.client import connected


async def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check DIR PLAN.json", file=sys.stderr)
        return 2
    url, token = held(Path(argv[0]))
    data = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    links = load_manifest(CORPUS / "manifest.toml").links
    async with connected(url, token) as call:
        refused = await check(data, call, links)
    steps = data.get("steps", []) if isinstance(data, dict) else []
    citations = sum(len(step.get("citations", [])) for step in steps)
    report = {"citations": citations, "refused": [asdict(one) for one in refused]}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if refused else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
