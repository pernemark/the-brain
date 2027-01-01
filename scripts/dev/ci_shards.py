"""Shard map for the backend tests in CI (M01-10): the workflow matrix and the coverage check.

Usage (from the repository root):
  python3 scripts/dev/ci_shards.py matrix [--map PATH]   print the matrix of the shards that have
      service containers, as JSON (workflow)
  python3 scripts/dev/ci_shards.py plain [--map PATH]    print the matrix of the jobs without
      services, one entry for each `job` name of the map (workflow)
  uv run python scripts/dev/ci_shards.py run-shard SLUG [--junit-dir DIR] [--map PATH]
      run one shard that has services (M12-121): its own tests and, with `beside`, those in a second
      pytest process next to them, on services of its own; then, alone, those of `alone`. The JUnit
      files are DIR/junit-<slug>.xml, junit-<slug>-2.xml and junit-<slug>-alone.xml.
  uv run python scripts/dev/ci_shards.py run JOB [--junit-dir DIR] [--map PATH]
      run the shards of the job side by side, each a pytest process of its own with its JUnit file
      DIR/junit-<slug>.xml (M12-83), and fail when one of them fails or a test was skipped.
  uv run python scripts/dev/ci_shards.py check [--map PATH]
      collect the tests of every shard and of the whole suite and fail unless each test is in
      exactly one process of one shard, none is empty, none holds a test the whole suite lacks,
      no shard without services holds a test of a leak suite and no process that has a neighbour
      does.
  uv run python scripts/dev/ci_shards.py times DIRECTORY
      judge the map by the JUnit files of several runs, unpacked as
      DIRECTORY/<run>/junit-<slug>.xml: per shard the median, lowest and highest sum of its test
      times, and the median of each slow file.
  scripts/dev/ci-shards.toml is the map; its header says how to add a directory and rebalance.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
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
# How often `run` looks whether one of its shards has ended.
POLL_S = 0.2
# A directory of this name holds a leak suite, which never runs without its services.
LEAK_DIRECTORY = "/leak/"
# The second process of a shard has services of its own (M12-121): the workflow gives each address
# of them as BESIDE_<name>. The variables below name no service instance, so both processes read one
# value; every other BRAIN_TEST_* variable must have a second value, another one than the first.
BESIDE = "BESIDE_"
VARIABLES = "BRAIN_TEST_"
SAME_IN_BOTH = frozenset(
    {
        "BRAIN_TEST_CHROME",  # the path of a program
        "BRAIN_TEST_S3_ACCESS_KEY",
        "BRAIN_TEST_S3_SECRET_KEY",
        "BRAIN_TEST_SMB_HOST",
        "BRAIN_TEST_SMB_SHARE",
        "BRAIN_TEST_SMB_USER",
        "BRAIN_TEST_OPENSEARCH_SECURE_USERNAME",
    }
)

Collector = Callable[[Sequence[str]], list[str]]


def load_map(path: Path) -> list[dict[str, str]]:
    """Return the shards as `slug`, `name`, `args` (pytest selection) and, for a shard of a job
    without services, `job`; ValueError if bad."""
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
        beside, alone = entry.get("beside", []), entry.get("alone", [])
        if not all(isinstance(value, list) for value in (ignore, deselect, beside, alone)):
            problems.append(f"shard {slug}: ignore, deselect, beside and alone must be lists")
            continue
        bad = [
            p for p in [*paths, *ignore, *deselect] if not isinstance(p, str) or not PATH.match(p)
        ]
        bad += [
            p for p in [*beside, *alone] if not (isinstance(p, str) and PATH.match(p)) or "::" in p
        ]
        if bad:
            problems.append(f"shard {slug}: entries must be plain test paths under tests/: {bad}")
            continue
        if "job" in entry and (beside or alone):
            problems.append(f"shard {slug}: a shard without services has no beside and no alone")
            continue
        left_out = [*(f"--ignore={p}" for p in ignore), *(f"--deselect={p}" for p in deselect)]

        # pytest does not apply --ignore to a path it is given by name, so what another process
        # runs is also taken out of the list. An empty list would make pytest collect everything.
        others = [*beside, *alone]
        own = [p for p in paths if p not in others]
        if not own:
            problems.append(f"shard {slug}: beside and alone leave no path for the first process")
            continue
        args = " ".join([*own, *left_out, *(f"--ignore={p}" for p in others)])
        shard = {"slug": slug, "name": f"tests-{slug}", "args": args}
        if beside:
            second = [p for p in beside if p not in alone]
            shard["beside"] = " ".join([*second, *left_out, *(f"--ignore={p}" for p in alone)])
        if alone:
            # Only what it names: a file that another shard's directory holds may come here.
            shard["alone"] = " ".join(alone)
        if "job" in entry:
            job = entry["job"]
            if not isinstance(job, str) or not SLUG.match(job):
                problems.append(f"shard {slug}: job must be 1 to 6 lower-case letters or digits")
                continue
            shard["job"] = job
        out.append(shard)
    # The check of a job is `tests-<job>` and its artifact `junit-<job>`: no shard's.
    for job in sorted({s["job"] for s in out if "job" in s} & slugs):
        problems.append(f"job {job}: a job must not have the slug of a shard")
    if problems:
        raise ValueError("; ".join(problems))
    return out


def parts(shard: Mapping[str, str]) -> dict[str, str]:
    """The pytest processes of a shard: the name of each JUnit file and its selection."""
    slug = shard["slug"]
    found = {slug: shard["args"]}
    if "beside" in shard:
        found[f"{slug}-2"] = shard["beside"]
    if "alone" in shard:
        found[f"{slug}-alone"] = shard["alone"]
    return found


def matrix(shards: list[dict[str, str]]) -> str:
    """The shards that have service containers, one job each; `split` says that the job needs the
    second set of services."""
    include: list[dict[str, str | bool]] = []
    for shard in shards:
        if "job" in shard:
            continue
        entry: dict[str, str | bool] = {k: shard[k] for k in ("slug", "name", "args")}
        if "beside" in shard:
            entry["split"] = True
        include.append(entry)
    return json.dumps({"include": include}, separators=(",", ":"))


def plain_matrix(shards: list[dict[str, str]]) -> str:
    """One entry for each job without services; ValueError if there is none, since GitHub refuses
    an empty matrix without saying why."""
    jobs = dict.fromkeys(s["job"] for s in shards if "job" in s)
    if not jobs:
        raise ValueError("the map has no shard with a `job`: the workflow's job `plain` needs one")
    include = [{"job": job, "name": f"tests-{job}"} for job in jobs]
    return json.dumps({"include": include}, separators=(",", ":"))


def skipped_tests(path: Path) -> list[str]:
    """The tests that the JUnit file says were skipped (an expected failure is written so too)."""
    from defusedxml import ElementTree  # here, as in `read_times`

    return [
        f"{case.get('classname')}::{case.get('name')}"
        for case in ElementTree.parse(path).iter("testcase")
        if case.find("skipped") is not None
    ]


def environments(env: Mapping[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The environments of the two processes of a shard; ValueError if they would share a service.

    Fails closed: a variable that is not known to be harmless in both must have a second value."""
    first = {name: value for name, value in env.items() if not name.startswith(BESIDE)}
    second = dict(first)
    shared: list[str] = []
    for name, value in first.items():
        if not name.startswith(VARIABLES) or name in SAME_IN_BOTH:
            continue
        other = env.get(BESIDE + name)
        if not other or other == value:
            shared.append(name)
        else:
            second[name] = other
    if shared:
        # Names only: a value may be a password.
        names = ", ".join(sorted(shared))
        raise ValueError(f"the two processes would share: {names} (no {BESIDE}<name> of its own)")
    return first, second


def side_by_side(
    selections: Mapping[str, tuple[str, Mapping[str, str]]], junit_dir: Path
) -> list[str]:
    """Run one pytest process for each name, all at once, and return what failed.

    The output of each is printed whole when it ends, so none hides or waits for another's: every
    process runs to its end."""
    problems: list[str] = []
    with tempfile.TemporaryDirectory() as logs:
        running: dict[str, subprocess.Popen[bytes]] = {}
        for name, (selection, env) in selections.items():
            junit = junit_dir / f"junit-{name}.xml"
            junit.unlink(missing_ok=True)  # an old file would stand in for a missing one
            # -p no:cacheprovider: the processes would write one .pytest_cache.
            cmd = [*PYTEST, *selection.split(), "-rs", "--durations=30", f"--junitxml={junit}"]
            with (Path(logs) / name).open("wb") as log:
                running[name] = subprocess.Popen(
                    [*cmd, "-p", "no:cacheprovider"],
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=dict(env),
                )
            print(f"ci-shards: started {name}", flush=True)
        while running:
            for name, proc in list(running.items()):
                code = proc.poll()
                if code is None:
                    continue
                del running[name]
                output = (Path(logs) / name).read_text(encoding="utf-8", errors="replace")
                print(f"===== {name}: exit {code} =====\n{output}===== end of {name} =====")
                sys.stdout.flush()
                if code != 0:
                    problems.append(f"shard {name} ended with {code}")
            time.sleep(POLL_S)
    return problems


def run_job(shards: list[dict[str, str]], job: str, junit_dir: Path) -> int:
    """Run the shards of `job` side by side and return 0 only if each passed and skipped nothing.

    In a job without services a skipped test would be a test that nothing runs, so each one is named
    and is an error; there is no list of exceptions."""
    own = [s for s in shards if s.get("job") == job]
    if not own:
        print(f"ci-shards: no shard of the map has the job {job!r}", file=sys.stderr)
        return 1
    junit_dir.mkdir(parents=True, exist_ok=True)
    selections = {s["slug"]: (s["args"], os.environ) for s in own}
    problems = side_by_side(selections, junit_dir)
    for shard in own:
        slug = shard["slug"]
        try:
            skipped = skipped_tests(junit_dir / f"junit-{slug}.xml")
        except (OSError, SyntaxError, ValueError) as exc:
            problems.append(f"shard {slug}: no readable JUnit file ({type(exc).__name__})")
            continue
        problems.extend(f"shard {slug} skipped {name}" for name in skipped)
    for message in problems:
        print(f"ci-shards: {message}", file=sys.stderr)
    return 1 if problems else 0


def run_shard(shards: list[dict[str, str]], slug: str, junit_dir: Path) -> int:
    """Run one shard with services: the processes side by side, then what runs alone, which is
    run also when one of the others failed."""
    own = [s for s in shards if s["slug"] == slug and "job" not in s]
    if not own:
        print(f"ci-shards: the map has no shard with services {slug!r}", file=sys.stderr)
        return 1
    shard = own[0]
    if "beside" in shard:
        try:
            first, second = environments(os.environ)
        except ValueError as exc:
            print(f"ci-shards: {exc}", file=sys.stderr)
            return 1
    else:
        first = second = {n: v for n, v in os.environ.items() if not n.startswith(BESIDE)}
    junit_dir.mkdir(parents=True, exist_ok=True)
    together = {slug: (shard["args"], first)}
    if "beside" in shard:
        together[f"{slug}-2"] = (shard["beside"], second)
    problems = side_by_side(together, junit_dir)
    if "alone" in shard:
        name = f"{slug}-alone"
        problems += side_by_side({name: (shard["alone"], first)}, junit_dir)
    for message in problems:
        print(f"ci-shards: {message}", file=sys.stderr)
    return 1 if problems else 0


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
    by_shard = {
        name: Counter(test_key(i) for i in collect(selection.split()))
        for s in shards
        for name, selection in parts(s).items()
    }
    found = [f"shard {slug} collects no test" for slug, counts in by_shard.items() if not counts]
    for shard in shards:
        neighbours = [shard["slug"], f"{shard['slug']}-2"] if "beside" in shard else []
        for name in neighbours if "job" not in shard else [shard["slug"]]:
            leaks = sorted(k for k in by_shard[name] if LEAK_DIRECTORY in k)
            if leaks:
                why = "has no services" if "job" in shard else "has a neighbour"
                found.append(
                    f"shard {name} {why} and holds a leak suite: {', '.join(leaks[:limit])}"
                )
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
    parser.add_argument(
        "command", choices=("matrix", "plain", "run", "run-shard", "check", "times")
    )
    parser.add_argument(
        "argument",
        nargs="?",
        help="a directory of JUnit files (`times`), a job (`run`) or a slug (`run-shard`)",
    )
    parser.add_argument("--map", type=Path, default=DEFAULT_MAP)
    parser.add_argument(
        "--junit-dir", type=Path, default=Path("junit"), help="for `run` and `run-shard`"
    )
    args = parser.parse_args(argv)
    if (args.argument is None) == (args.command in ("times", "run", "run-shard")):
        parser.error(
            "`times` takes a directory, `run` a job, `run-shard` a slug, the others nothing"
        )
    if args.command == "times":
        try:
            print("\n".join(report(read_times(Path(args.argument)))))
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
    if args.command == "plain":
        try:
            print(plain_matrix(shards))
        except ValueError as exc:
            print(f"ci-shards: {exc}", file=sys.stderr)
            return 1
        return 0
    if args.command == "run":
        return run_job(shards, args.argument, args.junit_dir)
    if args.command == "run-shard":
        return run_shard(shards, args.argument, args.junit_dir)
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
