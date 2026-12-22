"""Shard map for the backend tests in CI (M01-10): the workflow matrix and the coverage check.

Usage (from the repository root):
  python3 scripts/dev/ci_shards.py matrix [--map PATH]   print the job matrix as JSON (workflow)
  uv run python scripts/dev/ci_shards.py check [--map PATH]
      collect the tests of every shard and of the whole suite and fail unless each test is in
      exactly one shard, no shard is empty and no shard holds a test the whole suite lacks.
  scripts/dev/ci-shards.toml is the map; its header says how to add a directory and rebalance.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

DEFAULT_MAP = Path(__file__).resolve().parent / "ci-shards.toml"
# `ci<run id>-<slug>` is the test-services project suffix: at most 20 characters, and a run id has
# up to 11 digits, so a slug is at most 6.
SLUG = re.compile(r"^[a-z0-9]{1,6}$")
PATH = re.compile(r"^tests(/[A-Za-z0-9_][A-Za-z0-9_.-]*)*(::[A-Za-z_][A-Za-z0-9_]*)*$")

PYTEST: list[str] = ["uv", "run", "pytest"]

Collector = Callable[[Sequence[str]], list[str]]


def load_map(path: Path) -> list[dict[str, str]]:
    """Return the shards as `slug`, `name` and `args` (pytest selection); ValueError if bad."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    shards = data.get("shard")
    if not isinstance(shards, list) or not shards:
        raise ValueError("the map needs at least one [[shard]]")
    problems: list[str] = []
    out: list[dict[str, str]] = []
    slugs: set[str] = set()
    for i, entry in enumerate(shards, start=1):
        slug, paths = entry.get("slug"), entry.get("paths")
        ignore, deselect = entry.get("ignore", []), entry.get("deselect", [])
        if not isinstance(slug, str) or not SLUG.match(slug):
            problems.append(f"shard {i}: slug must be 1 to 6 lower-case letters or digits")
            continue
        if slug in slugs:
            problems.append(f"shard {slug}: slug used twice")
        slugs.add(slug)
        if not isinstance(paths, list) or not paths:
            problems.append(f"shard {slug}: paths must be a non-empty list")
            continue
        if not isinstance(ignore, list) or not isinstance(deselect, list):
            problems.append(f"shard {slug}: ignore and deselect must be lists")
            continue
        bad = [
            p for p in [*paths, *ignore, *deselect] if not isinstance(p, str) or not PATH.match(p)
        ]
        if bad:
            problems.append(f"shard {slug}: entries must be plain test paths under tests/: {bad}")
            continue
        args = " ".join(
            [*paths, *(f"--ignore={p}" for p in ignore), *(f"--deselect={p}" for p in deselect)]
        )
        out.append({"slug": slug, "name": f"tests-{slug}", "args": args})
    if problems:
        raise ValueError("; ".join(problems))
    return out


def matrix(shards: list[dict[str, str]]) -> str:
    return json.dumps({"include": shards}, separators=(",", ":"))


def collect_ids(selection: Sequence[str]) -> list[str]:
    """Test ids of `uv run pytest --collect-only -q <selection>` (all of testpaths if empty)."""
    cmd = [*PYTEST, "--collect-only", "-q", *selection]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode not in (0, 5):
        sys.stderr.write(proc.stdout[-2000:] + proc.stderr[-2000:])
        raise RuntimeError(
            f"collection failed (exit {proc.returncode}): {' '.join(selection) or 'all'}"
        )
    return [line for line in proc.stdout.splitlines() if "::" in line and not line.startswith(" ")]


def test_key(test_id: str) -> str:
    """The test id without its parameters: some tests build parameter ids from random bytes or
    identifiers, which differ from one collection to the next; the count per key still compares."""
    return test_id.split("[", 1)[0]


def problems(shards: list[dict[str, str]], collect: Collector, limit: int = 10) -> list[str]:
    """Return one message per way the shards fail to cover the suite exactly once.

    Tests are compared by `file::function` (and class) with the number of collected parameter sets.
    """
    whole = Counter(test_key(i) for i in collect([]))
    by_shard = {s["slug"]: Counter(test_key(i) for i in collect(s["args"].split())) for s in shards}
    found = [f"shard {slug} collects no test" for slug, counts in by_shard.items() if not counts]
    missing: list[str] = []
    doubled: list[str] = []
    extra: list[str] = []
    for key in sorted({*whole, *(k for counts in by_shard.values() for k in counts)}):
        held = [counts[key] for counts in by_shard.values() if counts[key]]
        if len(held) > 1:
            doubled.append(key)
        elif not held or sum(held) < whole[key]:
            missing.append(key)
        elif sum(held) > whole[key]:
            extra.append(key)
    for label, listed in (
        (
            "in no shard, or with fewer parameter sets than the suite (assign its directory in "
            "scripts/dev/ci-shards.toml)",
            missing,
        ),
        ("in more than one shard", doubled),
        ("in a shard but not in the whole suite, or with more parameter sets", extra),
    ):
        if listed:
            more = f", and {len(listed) - limit} more" if len(listed) > limit else ""
            found.append(f"{len(listed)} test(s) {label}: {', '.join(listed[:limit])}{more}")
    return found


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("command", choices=("matrix", "check"))
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP)
    args = parser.parse_args(argv)
    try:
        shards = load_map(args.map)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        print(f"ci-shards: bad map {args.map}: {exc}", file=sys.stderr)
        return 1
    if args.command == "matrix":
        print(matrix(shards))
        return 0
    try:
        found = problems(shards, collect_ids)
    except RuntimeError as exc:
        print(f"ci-shards: {exc}", file=sys.stderr)
        return 1
    for message in found:
        print(f"ci-shards: {message}", file=sys.stderr)
    if not found:
        print(f"ci-shards: {len(shards)} shards cover the suite exactly once")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
