"""The tables of ``snapshot_atoms_measure.py``'s ``results.jsonl`` (M08-25).

    uv run python scripts/dev/snapshot_atoms_report.py DIR/results.jsonl

p95 is by nearest rank: of 20 rounds, the 19th. A run cut off at its deadline counts with the time
at which it ended.
"""

from __future__ import annotations

import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

TEXTS = ("with", "without")


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def report(path: Path) -> None:
    records: list[dict[str, Any]] = [json.loads(line) for line in path.read_text().splitlines()]
    cells: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    same: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for one in records:
        if "same" in one:
            same[one["size"], one["word"]].append(one)
        else:
            cells[one["size"], one["word"], one["operation"], one["text"]].append(one)
    print("size word operation text | n | CPU median | wall median p95 | cut | files | load")
    for key in sorted(cells):
        runs = cells[key]
        walls = [run["wall"] for run in runs]
        cpu = statistics.median(run["cpu"] for run in runs)
        loads = [run["load"] for run in runs]
        files = sorted({run["files"] for run in runs if not run["cut"]})
        print(
            f"{' '.join(key)} | {len(runs)} | {cpu:.3f} | {statistics.median(walls):.2f} "
            f"{p95(walls):.2f} | {sum(run['cut'] for run in runs)} | {files} | "
            f"{min(loads):.1f}-{max(loads):.1f}"
        )
    print("\nthe same files in both texts, by round")
    for key in sorted(same):
        for what in ("every file", "step 1", "search_code"):
            seen = [one["same"][what] for one in same[key] if what in one["same"]]
            print(f"{' '.join(key)} {what}: {sum(seen)} of {len(seen)}")
        print(f"{' '.join(key)} files matched: {sorted({one['files'] for one in same[key]})}")
    print(
        "\nwithout to with, wall time, by round: median ratio and rounds that were quicker without"
    )
    for key in sorted({key[:3] for key in cells}):
        before, after = ({run["round"]: run["wall"] for run in cells[*key, t]} for t in TEXTS)
        ratios = [after[number] / before[number] for number in before]
        quicker = sum(ratio < 1 for ratio in ratios)
        print(f"{' '.join(key)}: {statistics.median(ratios):.2f}, {quicker} of {len(ratios)}")
    print("\nparts of search_code, median seconds (runs that were not cut off)")
    for key in sorted(cells):
        runs = [run for run in cells[key] if key[2] == "search_code" and not run["cut"]]
        if not runs:
            continue
        names = list(dict.fromkeys(name for run in runs for name in run["parts"]))
        parts = {name: statistics.median(r["parts"].get(name, 0.0) for r in runs) for name in names}
        rest = statistics.median(run["wall"] - sum(run["parts"].values()) for run in runs)
        told = ", ".join(f"{name} {value:.3f}" for name, value in parts.items())
        print(f"{key[0]} {key[1]} {key[3]} (n={len(runs)}): {told}, the rest {rest:.3f}")


if __name__ == "__main__":
    report(Path(sys.argv[1]))
