"""Shard map for the backend tests in CI (M01-10): the workflow matrix and the coverage check.

Usage (from the repository root):
  python3 scripts/dev/ci_shards.py matrix [--map PATH]   print the job matrix as JSON (workflow)
  uv run python scripts/dev/ci_shards.py check [--map PATH]
      collect the tests of every shard and of the whole suite and fail unless each test is in
      exactly one shard, no shard is empty and no shard holds a test the whole suite lacks.
  uv run python scripts/dev/ci_shards.py times DIRECTORY
      judge the map by the JUnit files of several runs, unpacked as
      DIRECTORY/<run>/junit-<slug>.xml: per shard the median, lowest and highest sum of its test
      times, and the median of each slow file.
  scripts/dev/ci-shards.toml is the map; its header says how to add a directory and rebalance.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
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
# 530 seconds of tests are a median job of 11 minutes (M12-82): a shard whose median is over it, by
# MIN_RUNS runs or more, is a reason to change the map. One slow job is not.
LIMIT_S = 530
MIN_RUNS = 8
SLOW_FILE_S = 60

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


def test_file(classname: str) -> str:
    """The test file of a JUnit `classname`: a dotted module, with the class for a test in one."""
    parts = classname.split(".")
    last = max((i for i, part in enumerate(parts) if part.startswith("test_")), default=None)
    if last is None:
        raise ValueError(f"no test module in {classname!r}")
    return "/".join(parts[: last + 1]) + ".py"


def read_times(directory: Path) -> dict[str, dict[str, dict[str, float]]]:
    """Test seconds by shard, run and file, from `<directory>/<run>/junit-<slug>.xml`; ValueError
    if there is no such file or one cannot be read."""
    # Imported here, not at the head: the job `plan` runs `matrix` with a python3 without packages.
    from defusedxml import ElementTree

    out: dict[str, dict[str, dict[str, float]]] = {}
    for path in sorted(directory.glob("*/junit-*.xml")):
        slug, run = path.stem.removeprefix("junit-"), path.parent.name
        files = out.setdefault(slug, {}).setdefault(run, {})
        try:
            for case in ElementTree.parse(path).iter("testcase"):
                name = test_file(case.attrib["classname"])
                files[name] = files.get(name, 0.0) + float(case.attrib["time"])
        # SyntaxError: not XML. ValueError: entities refused by defusedxml, or a bad value.
        except (OSError, SyntaxError, ValueError, KeyError) as exc:
            reason = " ".join(f"{type(exc).__name__}: {exc}".split())
            raise ValueError(f"cannot read {path}: {reason}") from exc
    if not out:
        raise ValueError(f"no <run>/junit-<slug>.xml under {directory}")
    return out


def report(times: dict[str, dict[str, dict[str, float]]]) -> list[str]:
    """One line per shard, then one per file of it whose median is over SLOW_FILE_S. A file's median
    is over the runs of the shard that hold it."""
    lines: list[str] = []
    all_runs = {run for runs in times.values() for run in runs}
    if len(all_runs) < MIN_RUNS:
        few = f"only {len(all_runs)} run(s): fewer than {MIN_RUNS}, too few to judge the map"
        lines.append(few)
    for slug, runs in sorted(times.items()):
        sums = [sum(files.values()) for files in runs.values()]
        median = statistics.median(sums)
        line = (
            f"{slug}: runs {len(sums)}, median {median:.1f} s, lowest {min(sums):.1f} s, "
            f"highest {max(sums):.1f} s"
        )
        if median > LIMIT_S:
            line += f"  OVER {LIMIT_S} s"
        if len(sums) < MIN_RUNS:
            line += f"  (fewer than {MIN_RUNS} runs)"
        lines.append(line)
        per_file: dict[str, list[float]] = {}
        for files in runs.values():
            for name, seconds in files.items():
                per_file.setdefault(name, []).append(seconds)
        slow = {name: statistics.median(values) for name, values in per_file.items()}
        for name, seconds in sorted(slow.items(), key=lambda item: (-item[1], item[0])):
            if seconds > SLOW_FILE_S:
                lines.append(f"  {name}: median {seconds:.1f} s")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0] if __doc__ else None)
    parser.add_argument("command", choices=("matrix", "check", "times"))
    parser.add_argument("directory", type=Path, nargs="?", help="the JUnit files, for `times`")
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP)
    args = parser.parse_args(argv)
    if (args.directory is None) == (args.command == "times"):
        parser.error("`times`, and only it, takes a directory")
    if args.command == "times":
        try:
            print("\n".join(report(read_times(args.directory))))
        except ValueError as exc:
            print(f"ci-shards: {exc}", file=sys.stderr)
            return 1
        return 0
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
