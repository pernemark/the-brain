"""The rank of code candidates (M08-6 criterion 3, decision 4). Synthetic data only."""

from __future__ import annotations

import random
from uuid import UUID

from brain.search.code_rank_calc import rank_key

LOW, HIGH = UUID(int=1), UUID(int=2)


def order(text: str, *paths: str) -> list[str]:
    shuffled = list(paths)
    random.Random(7).shuffle(shuffled)
    return sorted(shuffled, key=lambda path: rank_key(path, LOW, text))


def test_each_step_beats_the_next() -> None:
    ranked = [
        "a/b/c/d/e/f/g/needle",  # the file name is the text
        "a/b/c/d/e/f/needle.py",  # without its last extension it is
        "a/b/c/needles.py",  # the file name holds it
        "needle/x.py",  # the path holds it
        "x.py",  # the rest
    ]
    assert order("needle", *ranked) == ranked


def test_case_is_ignored_on_both_sides() -> None:
    ranked = ["a/NeEdLe", "a/Needle.PY", "x/aNEEDLEb.py", "NEEDLE/x.py", "x.py"]
    assert order("nEEDle", *ranked) == ranked


def test_only_the_last_extension_is_cut() -> None:
    assert order("a.tar", "x/a.tar.gz", "a.tar.b.c") == ["x/a.tar.gz", "a.tar.b.c"]
    # A leading dot is no extension.
    assert order("env", "a/.env", "a/environment/env.py") == ["a/environment/env.py", "a/.env"]


def test_ties_go_to_the_shorter_path_then_code_points_then_the_id() -> None:
    assert order("needle", "bb/x.py", "a/x.py") == ["a/x.py", "bb/x.py"]
    assert order("needle", "b/x.py", "a/x.py", "Z/x.py") == ["Z/x.py", "a/x.py", "b/x.py"]
    assert rank_key("a/x.py", LOW, "needle") < rank_key("a/x.py", HIGH, "needle")
