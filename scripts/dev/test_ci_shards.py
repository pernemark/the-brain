"""Tests of scripts/dev/ci_shards.py: map loading and the "every test exactly once" check.

Run: uv run python -m pytest scripts/dev/test_ci_shards.py -q  (outside `testpaths`, so CI runs it
by name in the `static` job). Synthetic trees only.
"""

from __future__ import annotations

import json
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
