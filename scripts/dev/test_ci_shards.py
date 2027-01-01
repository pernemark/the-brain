"""Tests of scripts/dev/ci_shards.py: map loading and the "every test exactly once" check.

Run: uv run python -m pytest scripts/dev/test_ci_shards.py -q  (outside `testpaths`, so CI runs it
by name in the `static` job). Synthetic trees only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import ci_shards
import pytest


def shards(**by_slug: str) -> list[dict[str, str]]:
    return [{"slug": s, "name": f"tests-{s}", "args": p} for s, p in by_slug.items()]


def fake(whole: list[str], per_path: dict[str, list[str]]) -> ci_shards.Collector:
    def collect(selection: Sequence[str]) -> list[str]:
        if not selection:
            return whole
        return [i for path in selection for i in per_path.get(path, [])]

    return collect


WHOLE = ["tests/a/test_x.py::t1", "tests/a/test_x.py::t2", "tests/b/test_y.py::t1"]
PER = {"tests/a": WHOLE[:2], "tests/b": WHOLE[2:]}


def test_exact_cover_passes() -> None:
    assert ci_shards.problems(shards(a="tests/a", b="tests/b"), fake(WHOLE, PER)) == []


def test_missing_file_or_directory_is_reported() -> None:
    found = ci_shards.problems(shards(a="tests/a"), fake(WHOLE, PER))
    assert len(found) == 1
    assert "in no shard" in found[0]
    assert "tests/b/test_y.py::t1" in found[0]


def test_new_top_level_directory_is_reported() -> None:
    whole = [*WHOLE, "tests/new/test_z.py::t1"]
    found = ci_shards.problems(shards(a="tests/a", b="tests/b"), fake(whole, PER))
    assert len(found) == 1
    assert "tests/new/test_z.py::t1" in found[0]


def test_duplicate_in_two_shards_is_reported() -> None:
    found = ci_shards.problems(shards(a="tests/a", b="tests/b", c="tests/a"), fake(WHOLE, PER))
    assert len(found) == 1
    assert "more than one shard" in found[0]


def test_empty_shard_is_reported() -> None:
    found = ci_shards.problems(shards(a="tests/a", b="tests/b", c="tests/none"), fake(WHOLE, PER))
    assert found == ["shard c collects no test"]


def test_id_outside_the_suite_is_reported() -> None:
    per = {**PER, "tests/b": [*PER["tests/b"], "scripts/other.py::t"]}
    found = ci_shards.problems(shards(a="tests/a", b="tests/b"), fake(WHOLE, per))
    assert len(found) == 1
    assert "not in the whole suite" in found[0]


def write_map(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "map.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_map_and_matrix(tmp_path: Path) -> None:
    path = write_map(
        tmp_path,
        '[[shard]]\nslug = "a"\npaths = ["tests/a", "tests/b/c.py"]\nignore = ["tests/b/d.py"]\n'
        'deselect = ["tests/b/c.py::test_x"]\n',
    )
    loaded = ci_shards.load_map(path)
    assert json.loads(ci_shards.matrix(loaded)) == {
        "include": [
            {
                "slug": "a",
                "name": "tests-a",
                "args": "tests/a tests/b/c.py --ignore=tests/b/d.py "
                "--deselect=tests/b/c.py::test_x",
            }
        ]
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        '[[shard]]\nslug = "toolong1"\npaths = ["tests/a"]\n',
        '[[shard]]\nslug = "A"\npaths = ["tests/a"]\n',
        '[[shard]]\nslug = "a"\npaths = []\n',
        '[[shard]]\nslug = "a"\npaths = ["src"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/../x"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a"]\nignore = "tests/b"\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a"]\ndeselect = ["tests/a::x y"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a"]\n[[shard]]\nslug = "a"\npaths = ["tests/b"]\n',
    ],
)
def test_bad_maps_are_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        ci_shards.load_map(write_map(tmp_path, text))


def test_real_pytest_collection_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in ("a", "b", "c"):
        directory = tmp_path / "tests" / name
        directory.mkdir(parents=True)
        (directory / f"test_{name}.py").write_text("def test_one():\n    pass\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    monkeypatch.setattr(
        ci_shards, "PYTEST", [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    )
    monkeypatch.chdir(tmp_path)
    good = write_map(
        tmp_path,
        '[[shard]]\nslug = "ab"\npaths = ["tests/a", "tests/b"]\n'
        '[[shard]]\nslug = "c"\npaths = ["tests/c"]\n',
    )
    assert ci_shards.main(["check", "--map", str(good)]) == 0
    short = tmp_path / "short.toml"
    short.write_text('[[shard]]\nslug = "ab"\npaths = ["tests/a", "tests/b"]\n', encoding="utf-8")
    assert ci_shards.main(["check", "--map", str(short)]) == 1
    assert "tests/c/test_c.py::test_one" in capsys.readouterr().err
    gone = tmp_path / "gone.toml"
    gone.write_text('[[shard]]\nslug = "x"\npaths = ["tests/nope"]\n', encoding="utf-8")
    assert ci_shards.main(["check", "--map", str(gone)]) == 1


def test_ignore_splits_one_directory_into_two_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "tests" / "a"
    directory.mkdir(parents=True)
    for name in ("one", "two"):
        (directory / f"test_{name}.py").write_text("def test_it():\n    pass\n", encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    monkeypatch.setattr(
        ci_shards, "PYTEST", [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    )
    monkeypatch.chdir(tmp_path)
    split = write_map(
        tmp_path,
        '[[shard]]\nslug = "rest"\npaths = ["tests/a"]\nignore = ["tests/a/test_two.py"]\n'
        '[[shard]]\nslug = "two"\npaths = ["tests/a/test_two.py"]\n',
    )
    assert ci_shards.main(["check", "--map", str(split)]) == 0


def test_random_parameter_ids_do_not_matter_but_their_count_does() -> None:
    first = ["tests/a/test_x.py::t[\\x01]", "tests/a/test_x.py::t[\\x02]"]
    second = ["tests/a/test_x.py::t[\\x07]", "tests/a/test_x.py::t[\\x09]"]
    calls = iter([first, second])

    def collect(selection: Sequence[str]) -> list[str]:
        return next(calls)

    assert ci_shards.problems(shards(a="tests/a"), collect) == []
    fewer = iter([first, second[:1]])
    found = ci_shards.problems(shards(a="tests/a"), lambda selection: next(fewer))
    assert len(found) == 1
    assert "fewer parameter sets" in found[0]


def test_deselect_splits_one_file_into_two_shards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "tests"
    directory.mkdir()
    (directory / "test_a.py").write_text(
        "def test_slow():\n    pass\n\n\ndef test_fast():\n    pass\n", encoding="utf-8"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    monkeypatch.setattr(
        ci_shards, "PYTEST", [sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    )
    monkeypatch.chdir(tmp_path)
    split = write_map(
        tmp_path,
        '[[shard]]\nslug = "slow"\npaths = ["tests/test_a.py::test_slow"]\n'
        '[[shard]]\nslug = "fast"\npaths = ["tests/test_a.py"]\n'
        'deselect = ["tests/test_a.py::test_slow"]\n',
    )
    assert ci_shards.main(["check", "--map", str(split)]) == 0


# The `concurrency` group of the `ci` workflow (M12-39 criterion 1), read as text: a mistake here
# would cancel a run of `main`, so the block is pinned line for line.
CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def test_only_a_newer_run_of_the_same_pull_request_cancels_a_run() -> None:
    text = CI.read_text(encoding="utf-8")
    # One `concurrency` key in the file, at the top level: no job has a group of its own.
    assert [line for line in text.splitlines() if line.strip().startswith("concurrency:")] == [
        "concurrency:"
    ]
    block = text.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert block == [
        # A pull request's group holds its ref; the group of every other event holds the run's id.
        "  group: ci-${{ github.event_name == 'pull_request' && github.ref || github.run_id }}",
        # Only pull requests cancel.
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}",
    ]


# `times` (M12-82 decision 3), on files made here.
def junit(root: Path, run: str, slug: str, *cases: tuple[str, str, float]) -> None:
    (root / run).mkdir(parents=True, exist_ok=True)
    body = "".join(
        f'<testcase classname="{cls}" name="{name}" time="{t}" />' for cls, name, t in cases
    )
    (root / run / f"junit-{slug}.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite>{body}</testsuite>'
        "</testsuites>",
        encoding="utf-8",
    )


def times(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, list[str], str]:
    code = ci_shards.main(["times", str(root)])
    out = capsys.readouterr()
    return code, out.out.splitlines(), out.err


def test_times_takes_the_median_of_an_odd_and_an_even_number_of_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run, seconds in enumerate((10, 20, 90)):
        junit(tmp_path, f"r{run}", "odd", ("tests.a.test_x", "t", seconds))
    for run, seconds in enumerate((10, 20, 30, 100)):
        junit(tmp_path, f"r{run}", "even", ("tests.b.test_y", "t", seconds))
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    assert "odd: runs 3, median 20.0 s, lowest 10.0 s, highest 90.0 s  (fewer than 8 runs)" in out
    assert "even: runs 4, median 25.0 s, lowest 10.0 s, highest 100.0 s  (fewer than 8 runs)" in out


def test_times_sums_the_tests_of_a_shard_and_names_its_slow_files(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run in range(8):
        junit(
            tmp_path,
            str(run),
            "a",
            ("tests.a.test_slow", "t[1]", 40),
            ("tests.a.test_slow.TestIt", "t[2]", 25 + run),
            ("tests.a.test_edge", "t", 60),
            ("tests.test_top", "t", 1),
        )
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    assert out == [
        "a: runs 8, median 129.5 s, lowest 126.0 s, highest 133.0 s",
        "  tests/a/test_slow.py: median 68.5 s",
    ]


def test_times_counts_a_shard_only_in_the_runs_that_have_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run in range(9):
        junit(tmp_path, str(run), "all", ("tests.a.test_x", "t", 70))
        if run:
            junit(tmp_path, str(run), "new", ("tests.b.test_y", "t", 100 + run))
    junit(tmp_path, "0", "once", ("tests.c.test_z", "t", 5))
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    assert "new: runs 8, median 104.5 s, lowest 101.0 s, highest 108.0 s" in out
    assert "  tests/b/test_y.py: median 104.5 s" in out
    assert "once: runs 1, median 5.0 s, lowest 5.0 s, highest 5.0 s  (fewer than 8 runs)" in out


def test_times_counts_each_test_of_a_shared_file_in_its_own_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = "tests.connectors.web.test_pass_memory"
    for run in range(8):
        junit(tmp_path, str(run), "memmix", (module, "test_the_mixed_worst_case", 150))
        junit(tmp_path, str(run), "memurl", (module, "test_a_view_of_many_pages[a]", 300))
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    assert out == [
        "memmix: runs 8, median 150.0 s, lowest 150.0 s, highest 150.0 s",
        "  tests/connectors/web/test_pass_memory.py: median 150.0 s",
        "memurl: runs 8, median 300.0 s, lowest 300.0 s, highest 300.0 s",
        "  tests/connectors/web/test_pass_memory.py: median 300.0 s",
    ]


def test_times_marks_a_median_over_530_seconds_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run in range(8):
        junit(tmp_path, str(run), "at", ("tests.a.test_x", "t", 530))
        junit(tmp_path, str(run), "over", ("tests.b.test_y", "t", 530.5))
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    shard_lines = [line for line in out if not line.startswith("  ")]
    assert shard_lines == [
        "at: runs 8, median 530.0 s, lowest 530.0 s, highest 530.0 s",
        "over: runs 8, median 530.5 s, lowest 530.5 s, highest 530.5 s  OVER 530 s",
    ]


def test_times_says_when_there_are_seven_runs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for run in range(7):
        junit(tmp_path, str(run), "a", ("tests.a.test_x", "t", 1))
    code, out, _ = times(tmp_path, capsys)
    assert code == 0
    assert out == [
        "only 7 run(s): fewer than 8, too few to judge the map",
        "a: runs 7, median 1.0 s, lowest 1.0 s, highest 1.0 s  (fewer than 8 runs)",
    ]


@pytest.mark.parametrize(
    "content",
    [
        None,
        "no xml at all",
        '<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "b">]><testsuites>&a;</testsuites>',
        '<testsuites><testcase classname="tests.a.test_x" name="t" /></testsuites>',
        '<testsuites><testcase classname="other.module" name="t" time="1" /></testsuites>',
    ],
    ids=["no file", "not xml", "entities", "no time", "no test module"],
)
def test_times_refuses_what_it_cannot_read_with_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None
) -> None:
    if content is not None:
        (tmp_path / "1").mkdir()
        (tmp_path / "1" / "junit-a.xml").write_text(content, encoding="utf-8")
    code, out, err = times(tmp_path, capsys)
    assert code == 1
    assert out == []
    assert len(err.splitlines()) == 1
    assert err.startswith("ci-shards: ")


def test_matrix_needs_no_installed_package() -> None:
    # The job `plan` runs it with a plain python3: -S leaves out every installed package.
    script = Path(ci_shards.__file__)
    proc = subprocess.run(
        [sys.executable, "-S", str(script), "matrix"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_the_stand_ins_are_removed_only_after_a_checkout() -> None:
    job = CI.read_text(encoding="utf-8").split("\n  tests:\n", 1)[1].split("\n  plain:\n", 1)[0]
    steps = [step.splitlines() for step in job.split("\n    steps:\n", 1)[1].split("\n      - ")]

    def value(step: list[str], key: str) -> list[str]:
        lines = [line.strip().removeprefix("- ") for line in step]
        return [line.split(": ", 1)[1] for line in lines if line.startswith(f"{key}: ")]

    checkout = [
        s for s in steps if any(v.startswith("actions/checkout@") for v in value(s, "uses"))
    ]
    remove = [s for s in steps if value(s, "name") == ["Remove the stand-ins"]]
    assert len(checkout) == 1
    assert len(remove) == 1
    ids = value(checkout[0], "id")
    assert len(ids) == 1
    assert value(remove[0], "if") == [f"always() && steps.{ids[0]}.outcome == 'success'"]


# Jobs without services (M12-83).
PLAIN_MAP = (
    '[[shard]]\nslug = "a"\njob = "free"\npaths = ["tests/a"]\n'
    '[[shard]]\nslug = "b"\njob = "free"\npaths = ["tests/b"]\n'
    '[[shard]]\nslug = "c"\npaths = ["tests/c"]\n'
    '[[shard]]\nslug = "d"\njob = "mem"\npaths = ["tests/d"]\n'
)


def test_a_shard_with_a_job_is_in_the_plain_matrix_and_not_in_the_other(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = str(write_map(tmp_path, PLAIN_MAP))
    assert ci_shards.main(["matrix", "--map", path]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "include": [{"slug": "c", "name": "tests-c", "args": "tests/c"}]
    }
    assert ci_shards.main(["plain", "--map", path]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "include": [{"job": "free", "name": "tests-free"}, {"job": "mem", "name": "tests-mem"}]
    }


def test_a_map_without_a_plain_shard_gives_an_error_and_no_empty_matrix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_map(tmp_path, '[[shard]]\nslug = "a"\npaths = ["tests/a"]\n')
    assert ci_shards.main(["plain", "--map", str(path)]) == 1
    out = capsys.readouterr()
    assert out.out == ""
    assert len(out.err.splitlines()) == 1
    assert "no shard with a `job`" in out.err


@pytest.mark.parametrize(
    "job",
    ["1", '["free"]', '""', '"Free"', '"toolong1"', '"a b"', '"a"', '"c"'],
    ids=["number", "list", "empty", "capital", "long", "space", "own slug", "another's slug"],
)
def test_a_bad_job_name_is_refused_with_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], job: str
) -> None:
    path = write_map(
        tmp_path,
        f'[[shard]]\nslug = "a"\njob = {job}\npaths = ["tests/a"]\n'
        '[[shard]]\nslug = "c"\npaths = ["tests/c"]\n',
    )
    for command in ("matrix", "plain"):
        assert ci_shards.main([command, "--map", str(path)]) == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert len(out.err.splitlines()) == 1
        assert "job" in out.err


def test_a_shard_without_services_holds_no_leak_suite() -> None:
    whole = ["tests/a/leak/test_x.py::t", "tests/b/test_no_leak.py::t"]
    per = {"tests/a": whole[:1], "tests/b": whole[1:]}
    plain = [{**s, "job": "free"} for s in shards(a="tests/a")]
    found = ci_shards.problems([*plain, *shards(b="tests/b")], fake(whole, per))
    assert found == ["shard a has no services and holds a leak suite: tests/a/leak/test_x.py::t"]
    assert ci_shards.problems(shards(a="tests/a", b="tests/b"), fake(whole, per)) == []


# `run`, on shards made here: each is a real pytest process of its own.
def run_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str, second: str, job: str = "free"
) -> tuple[int, str]:
    """Run the job of the shards `one` and `two`, whose test files hold `first` and `second`."""
    for name, body in (("one", first), ("two", second)):
        (tmp_path / "tests" / name).mkdir(parents=True)
        (tmp_path / "tests" / name / f"test_{name}.py").write_text(body, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    monkeypatch.setattr(ci_shards, "PYTEST", [sys.executable, "-m", "pytest"])
    monkeypatch.chdir(tmp_path)
    path = write_map(
        tmp_path,
        '[[shard]]\nslug = "one"\njob = "free"\npaths = ["tests/one"]\n'
        '[[shard]]\nslug = "two"\njob = "free"\npaths = ["tests/two"]\n',
    )
    printed: list[str] = []

    def spy(*values: object, **options: object) -> None:
        text = " ".join(str(v) for v in values)
        printed.append(text)
        # A shard that waits for this file learns that the other's output is out.
        ended = re.search(r"===== end of (\w+) =====", text)
        if ended:
            (tmp_path / f"printed-{ended[1]}").touch()

    monkeypatch.setattr(ci_shards, "print", spy, raising=False)
    code = ci_shards.main(["run", job, "--junit-dir", str(tmp_path / "junit"), "--map", str(path)])
    return code, "\n".join(printed)


def quick(marker: str, ok: bool = True) -> str:
    return f"def test_{marker}():\n    print('says-{marker}')\n    assert {ok}\n"


def waits_for(other: str, marker: str, ok: bool = True) -> str:
    """A test that goes on only when the output of the shard `other` is printed."""
    return (
        "import time\nfrom pathlib import Path\n\n\n"
        f"def test_{marker}():\n"
        "    deadline = time.monotonic() + 60\n"
        f"    while not Path('printed-{other}').exists() and time.monotonic() < deadline:\n"
        "        time.sleep(0.05)\n"
        f"    Path('ran-to-its-end-{marker}').touch()\n"
        f"    print('says-{marker}')\n"
        f"    assert Path('printed-{other}').exists(), 'the other was not printed while I ran'\n"
        f"    assert {ok}\n"
    )


def test_run_two_green_shards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = run_two(tmp_path, monkeypatch, quick("first"), waits_for("one", "second"))
    assert code == 0, out
    assert "===== one: exit 0 =====" in out
    assert "===== two: exit 0 =====" in out
    assert sorted(p.name for p in (tmp_path / "junit").iterdir()) == [
        "junit-one.xml",
        "junit-two.xml",
    ]


@pytest.mark.parametrize(
    ("first_ok", "second_ok"), [(False, True), (True, False)], ids=["red first", "red last"]
)
def test_run_a_red_shard_makes_the_job_red_and_both_run_to_their_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_ok: bool,
    second_ok: bool,
) -> None:
    code, out = run_two(
        tmp_path,
        monkeypatch,
        quick("first", first_ok),
        waits_for("one", "second", second_ok),
    )
    assert code == 1
    assert (tmp_path / "ran-to-its-end-second").exists()
    # The output of each is whole, under its name. That the first to end was printed while the
    # other still ran is what the other's own assertion says: it passes unless asked to fail.
    one = out.split("===== one: exit ", 1)[1].split("===== end of one =====", 1)[0]
    two = out.split("===== two: exit ", 1)[1].split("===== end of two =====", 1)[0]
    assert ("1 passed" if first_ok else "1 failed") in one
    assert ("1 passed" if second_ok else "1 failed") in two
    assert "AssertionError: the other was not printed" not in two
    red = "one" if not first_ok else "two"
    assert f"ci-shards: shard {red} ended with 1" in out


def test_run_a_shard_that_collects_nothing_is_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = run_two(tmp_path, monkeypatch, quick("first"), "")
    assert code == 1
    assert "ci-shards: shard two ended with 5" in out


def test_run_names_a_skipped_test_and_is_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    skips = "import pytest\n\n\ndef test_needs_a_service():\n    pytest.skip('none')\n"
    code, out = run_two(tmp_path, monkeypatch, quick("first"), skips)
    assert code == 1
    assert "ci-shards: shard two skipped tests.two.test_two::test_needs_a_service" in out


def test_run_is_red_when_a_junit_file_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "junit").mkdir()
    # One left from before does not stand in for it.
    (tmp_path / "junit" / "junit-two.xml").write_text("<testsuites />", encoding="utf-8")
    leaves = "import os\n\n\ndef test_leaves():\n    os._exit(0)\n"
    code, out = run_two(tmp_path, monkeypatch, quick("first"), leaves)
    assert code == 1
    assert "ci-shards: shard two: no readable JUnit file" in out


def test_run_refuses_a_job_that_no_shard_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, out = run_two(tmp_path, monkeypatch, quick("first"), quick("second"), job="none")
    assert code == 1
    assert out == "ci-shards: no shard of the map has the job 'none'"
    assert not (tmp_path / "junit").exists()


def test_no_job_without_services_runs_more_than_two_shards_side_by_side() -> None:
    jobs = [s["job"] for s in ci_shards.load_map(ci_shards.DEFAULT_MAP) if "job" in s]
    assert jobs
    assert {job: jobs.count(job) for job in jobs if jobs.count(job) > 2} == {}


# The workflow, read as text without its comment lines.
def workflow_jobs() -> tuple[str, dict[str, str]]:
    """What stands before `jobs:`, and the text of each job."""
    lines = CI.read_text(encoding="utf-8").splitlines()
    text = "\n".join(line for line in lines if not line.strip().startswith("#"))
    head, body = text.split("\njobs:\n", 1)
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", body + "\n", flags=re.MULTILINE)
    return head, dict(zip(parts[1::2], parts[2::2], strict=True))


def test_the_job_without_services_has_none() -> None:
    head, jobs = workflow_jobs()
    plain = jobs["plain"]
    for text in (head, plain):
        assert "BRAIN_TEST" not in text
    for word in ("services:", "env:", "test-services.sh", "GITHUB_ENV", "docker", "container:"):
        assert word not in plain, word
    lines = [line.strip() for line in plain.splitlines()]
    assert "matrix: ${{ fromJSON(needs.plan.outputs.plain) }}" in lines
    assert [line for line in lines if "ci_shards.py" in line] == [
        "run: uv run python scripts/dev/ci_shards.py run ${{ matrix.job }} "
        '--junit-dir "$RUNNER_TEMP/junit"'
    ]
    plan = [line.strip() for line in jobs["plan"].splitlines()]
    assert "plain: ${{ steps.matrix.outputs.plain }}" in plan
    assert 'plain="$(python3 scripts/dev/ci_shards.py plain)"' in plan
    assert 'echo "plain=$plain" >>"$GITHUB_OUTPUT"' in plan


def test_the_gate_needs_every_other_job_and_counts_them() -> None:
    _, jobs = workflow_jobs()
    others = sorted(name for name in jobs if name != "ci")
    assert "plain" in others
    needs = re.findall(r"^    needs: \[(.*)\]$", jobs["ci"], flags=re.MULTILINE)
    assert len(needs) == 1
    assert sorted(needs[0].split(", ")) == others
    assert re.findall(r"length == (\d+)", jobs["ci"]) == [str(len(others))]


# Two processes in a job with services (M12-121).
SPLIT_MAP = (
    '[[shard]]\nslug = "a"\npaths = ["tests/a", "tests/b/test_x.py", "tests/b/test_y.py"]\n'
    'ignore = ["tests/a/test_skip.py"]\n'
    'beside = ["tests/a/test_two.py", "tests/b/test_y.py"]\n'
    'alone = ["tests/a/test_slow.py", "tests/c/leak/test_l.py"]\n'
)


def test_what_beside_and_alone_name_leaves_the_first_process(tmp_path: Path) -> None:
    (shard,) = ci_shards.load_map(write_map(tmp_path, SPLIT_MAP))
    skip = "--ignore=tests/a/test_skip.py"
    others = (
        "--ignore=tests/a/test_two.py --ignore=tests/b/test_y.py "
        "--ignore=tests/a/test_slow.py --ignore=tests/c/leak/test_l.py"
    )
    # A path given by name is not ignored by pytest, so `test_y.py` is not in the list either.
    assert ci_shards.parts(shard) == {
        "a": f"tests/a tests/b/test_x.py {skip} {others}",
        "a-2": f"tests/a/test_two.py tests/b/test_y.py {skip} "
        "--ignore=tests/a/test_slow.py --ignore=tests/c/leak/test_l.py",
        "a-alone": "tests/a/test_slow.py tests/c/leak/test_l.py",
    }
    assert json.loads(ci_shards.matrix([shard]))["include"][0]["split"] is True


@pytest.mark.parametrize(
    "text",
    [
        '[[shard]]\nslug = "a"\njob = "free"\npaths = ["tests/a"]\nalone = ["tests/a/t.py"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a"]\nbeside = ["tests/a/test_x.py::test_one"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a/test_x.py"]\nbeside = ["tests/a/test_x.py"]\n',
        '[[shard]]\nslug = "a"\npaths = ["tests/a"]\nalone = "tests/a/test_x.py"\n',
    ],
)
def test_bad_beside_and_alone_are_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError, match="shard a"):
        ci_shards.load_map(write_map(tmp_path, text))


@pytest.mark.parametrize(
    ("lists", "refused"),
    [
        # nothing names it: a new file of a leak suite lands in the first process
        ('beside = ["tests/a/test_two.py"]\n', True),
        ('beside = ["tests/a/leak/test_l.py"]\n', True),
        ('beside = ["tests/a/test_two.py"]\nalone = ["tests/a/leak/test_l.py"]\n', False),
    ],
    ids=["first", "beside", "alone"],
)
def test_a_leak_suite_has_no_neighbour(tmp_path: Path, lists: str, refused: bool) -> None:
    text = '[[shard]]\nslug = "a"\npaths = ["tests/a"]\n' + lists
    every = ["tests/a/test_one.py::t", "tests/a/test_two.py::t", "tests/a/leak/test_l.py::t"]

    def collect(selection: Sequence[str]) -> list[str]:
        named = [p for p in selection if not p.startswith("--ignore=")]
        ignored = [p.split("=", 1)[1] for p in selection if p.startswith("--ignore=")]
        return [
            i
            for i in every
            if (not named or any(i.startswith(p) for p in named))
            and i.split("::")[0] not in ignored
        ]

    found = ci_shards.problems(ci_shards.load_map(write_map(tmp_path, text)), collect)
    assert any("has a neighbour and holds a leak suite" in m for m in found) is refused


ADDRESSES = {
    "BRAIN_TEST_DATABASE_URL": "postgresql://127.0.0.1:5432/x",
    "BRAIN_TEST_ZOEKT_SPOOL_DIR": "/one/spool",
    "BRAIN_TEST_S3_ACCESS_KEY": "synthetic-key",
}
SECOND = {
    "BESIDE_BRAIN_TEST_DATABASE_URL": "postgresql://127.0.0.1:5433/x",
    "BESIDE_BRAIN_TEST_ZOEKT_SPOOL_DIR": "/two/spool",
}


def test_the_second_process_reads_its_own_addresses() -> None:
    first, second = ci_shards.environments({**ADDRESSES, **SECOND, "HOME": "/h"})
    assert first == {**ADDRESSES, "HOME": "/h"}
    assert second == {
        **ADDRESSES,
        "HOME": "/h",
        "BRAIN_TEST_DATABASE_URL": "postgresql://127.0.0.1:5433/x",
        "BRAIN_TEST_ZOEKT_SPOOL_DIR": "/two/spool",
    }


@pytest.mark.parametrize("name", ["BRAIN_TEST_DATABASE_URL", "BRAIN_TEST_ZOEKT_SPOOL_DIR"])
@pytest.mark.parametrize("how", ["the same", "none"])
def test_a_shared_address_is_refused_and_no_value_is_named(name: str, how: str) -> None:
    env = {**ADDRESSES, **SECOND}
    if how == "none":
        del env[f"BESIDE_{name}"]
    else:
        env[f"BESIDE_{name}"] = env[name]
    with pytest.raises(ValueError, match=name) as raised:
        ci_shards.environments(env)
    assert ADDRESSES[name] not in str(raised.value)


def split_shard(tmp_path: Path, tests: dict[str, str]) -> list[dict[str, str]]:
    return [
        {
            "slug": "a",
            "name": "tests-a",
            "args": tests["one"],
            "beside": tests["two"],
            "alone": tests["alone"],
        }
    ]


def shard_env(monkeypatch: pytest.MonkeyPatch, *, shared: bool = False) -> None:
    for name in list(os.environ):
        if name.startswith(("BRAIN_TEST_", "BESIDE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("BRAIN_TEST_ZOEKT_URL", "http://127.0.0.1:1")
    second = "http://127.0.0.1:1" if shared else "http://127.0.0.1:2"
    monkeypatch.setenv("BESIDE_BRAIN_TEST_ZOEKT_URL", second)


def reads(port: int, other: int) -> str:
    """A test that says it runs, waits for the `other` to say so, and expects its own address."""
    return f"""import os, pathlib, time

def test_it():
    pathlib.Path('at-{port}').touch()
    deadline = time.monotonic() + 30
    while not pathlib.Path('at-{other}').exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert pathlib.Path('at-{other}').exists(), 'the other does not run beside this one'
    assert os.environ['BRAIN_TEST_ZOEKT_URL'].endswith(':{port}')
    pathlib.Path('ended-{port}').touch()
"""


def test_run_shard_runs_two_side_by_side_then_the_third_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ci_shards, "PYTEST", [sys.executable, "-m", "pytest"])
    shard_env(monkeypatch)
    alone = (
        "import os, pathlib\n\ndef test_after():\n"
        "    assert pathlib.Path('ended-1').exists() and pathlib.Path('ended-2').exists()\n"
        "    assert os.environ['BRAIN_TEST_ZOEKT_URL'].endswith(':1')\n"
    )
    sources = {"one": reads(1, 2), "two": reads(2, 1), "alone": alone}
    for name, source in sources.items():
        (tmp_path / f"test_{name}.py").write_text(source, encoding="utf-8")
    shards = split_shard(tmp_path, {name: f"test_{name}.py" for name in sources})
    assert ci_shards.run_shard(shards, "a", tmp_path / "junit") == 0
    written = sorted(p.name for p in (tmp_path / "junit").iterdir())
    assert written == ["junit-a-2.xml", "junit-a-alone.xml", "junit-a.xml"]


def test_run_shard_is_red_for_one_process_and_still_runs_the_one_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ci_shards, "PYTEST", [sys.executable, "-m", "pytest"])
    shard_env(monkeypatch)
    for name, ok in (("one", True), ("two", False), ("alone", True)):
        source = f"def test_it():\n    assert {ok}\n"
        (tmp_path / f"test_{name}.py").write_text(source, encoding="utf-8")
    shards = split_shard(tmp_path, {n: f"test_{n}.py" for n in ("one", "two", "alone")})
    assert ci_shards.run_shard(shards, "a", tmp_path / "junit") == 1
    assert (tmp_path / "junit" / "junit-a-alone.xml").is_file()


def test_run_shard_starts_nothing_on_a_shared_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shard_env(monkeypatch, shared=True)
    shards = split_shard(tmp_path, {n: f"test_{n}.py" for n in ("one", "two", "alone")})
    assert ci_shards.run_shard(shards, "a", tmp_path / "junit") == 1
    assert "BRAIN_TEST_ZOEKT_URL" in capsys.readouterr().err
    assert not (tmp_path / "junit").exists()


def test_the_workflow_gives_the_second_process_services_of_its_own() -> None:
    _, jobs = workflow_jobs()
    tests = jobs["tests"]
    for service in ("postgres_2", "opensearch_2", "s3_2"):
        assert f"      {service}:\n        image: ${{{{ matrix.split && " in tests
    for name in ("DATABASE_URL", "OPENSEARCH_URL", "S3_ENDPOINT"):
        assert f"BESIDE_BRAIN_TEST_{name}: " in tests
    assert 'start "cb${GITHUB_RUN_ID}-${{ matrix.slug }}" BESIDE_\n' in tests
    assert "ci_shards.py run-shard ${{ matrix.slug }}" in tests
