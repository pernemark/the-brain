"""Tests of scripts/dev/ci_shards.py: map loading and the "every test exactly once" check.

Run: uv run python -m pytest scripts/dev/test_ci_shards.py -q  (outside `testpaths`, so CI runs it
by name in the `static` job). Synthetic trees only.
"""

from __future__ import annotations

import json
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
    job = CI.read_text(encoding="utf-8").split("\n  tests:\n", 1)[1].split("\n  ci:\n", 1)[0]
    steps = [step.splitlines() for step in job.split("\n    steps:\n", 1)[1].split("\n      - ")]

    def value(step: list[str], key: str) -> list[str]:
        lines = [line.strip().removeprefix("- ") for line in step]
        return [line.split(": ", 1)[1] for line in lines if line.startswith(f"{key}: ")]

    checkout = [s for s in steps if value(s, "uses") == ["actions/checkout@v4"]]
    remove = [s for s in steps if value(s, "name") == ["Remove the stand-ins"]]
    assert len(checkout) == 1
    assert len(remove) == 1
    ids = value(checkout[0], "id")
    assert len(ids) == 1
    assert value(remove[0], "if") == [f"always() && steps.{ids[0]}.outcome == 'success'"]
