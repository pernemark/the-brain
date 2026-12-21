"""Keys, branch names, object ids and tree paths (M05-7 criterion 3). Pure, except the property
test, which runs ``git check-ref-format --branch`` in the test process."""

from __future__ import annotations

import random
import subprocess

import pytest

from brain.core.connector_errors import InvalidValue
from brain.core.git_ref_policy import (
    MAX_BRANCHES,
    branch_ok,
    check_branches,
    check_key,
    check_max_bytes,
    check_path,
    check_sha,
    key_ok,
    path_ok,
    sha_ok,
)
from tests.core.git_support import GIT, git  # noqa: F401  (fixture)


class Text(str):
    pass


def test_keys() -> None:
    for good in ("r1", "r9223372036854775807", "a", "0_x-y", "a" * 64):
        assert key_ok(good)
        assert check_key(good) == good
    for bad in ("R1", "-r", "r/1", "..", "r 1", "a" * 65, "rä", "", "_r", "r.git", Text("r1"), 1):
        assert not key_ok(bad)
        with pytest.raises(InvalidValue) as info:
            check_key(bad)
        assert str(info.value) == "the mirror key is not valid"


def test_branches() -> None:
    for good in ("main", "release/1.2", "feature/a-b_c", "v1.0", "a@b", "x" * 255):
        assert branch_ok(good)
    refused = [
        "-x",
        "a..b",
        "a@{b",
        "a.lock",
        "a/b.lock",
        "a//b",
        "/a",
        "a/",
        "a b",
        "a\x01b",
        "a\x7fb",
        "a~b",
        "a^b",
        "a:b",
        "a?b",
        "a*b",
        "a[b",
        "a\\b",
        "x" * 256,
        "@",
        "HEAD",
        "",
        "a.",
        ".a",
        "a/.b",
        "ä",
        Text("main"),
        b"main",
        None,
    ]
    for bad in refused:
        assert not branch_ok(bad), bad
    assert check_branches(["main", "dev"]) == ("main", "dev")
    assert check_branches(("main",)) == ("main",)
    assert len(check_branches([f"b{n}" for n in range(MAX_BRANCHES)])) == MAX_BRANCHES
    for bad_list in (
        [],
        ["main", "main"],
        [f"b{n}" for n in range(MAX_BRANCHES + 1)],
        ["main", "a..b"],
        "main",
        {"main"},
        (b for b in ["main"]),
    ):
        with pytest.raises(InvalidValue):
            check_branches(bad_list)


def test_shas() -> None:
    for good in ("0" * 40, "a" * 40, "0123456789abcdef" * 4):
        assert sha_ok(good)
        assert check_sha(good) == good
    for bad in (
        "A" * 40,
        "0" * 39,
        "0" * 41,
        "0" * 63,
        "0" * 65,
        "HEAD",
        "HEAD~1",
        "main",
        ":/x",
        "a..b",
        "@{u}",
        Text("0" * 40),
        b"0" * 40,
        None,
    ):
        assert not sha_ok(bad)
        with pytest.raises(InvalidValue):
            check_sha(bad)


def test_paths_and_max_bytes() -> None:
    for good in (b"a", b"a/b", b":/x", b"*", b"a[1]", b"\xff\n", b"x" * 4096):
        assert path_ok(good)
        assert check_path(good) == good
    for bad in (
        b"",
        b"/a",
        b"a/",
        b"a//b",
        b".",
        b"..",
        b"a/../b",
        b"a/./b",
        b"a\x00b",
        b"x" * 4097,
        "a",
        bytearray(b"a"),
    ):
        assert not path_ok(bad)
        with pytest.raises(InvalidValue):
            check_path(bad)
    assert check_max_bytes(1, 10) == 1
    assert check_max_bytes(10, 10) == 10
    for wrong in (0, 11, True, 1.0, "1", None):
        with pytest.raises(InvalidValue):
            check_max_bytes(wrong, 10)


ALPHABET = "abz09-_./@{}~^:?*[\\ \x01.lockHEAD"


def _names(count: int) -> list[str]:
    rng = random.Random(20261221)
    parts = ["a", "b", ".", "/", "-", "@", "{", ".lock", "..", "//", "x.y", "~", " ", "HEAD", "_"]
    names: list[str] = []
    for _ in range(count):
        if rng.random() < 0.5:
            name = "".join(rng.choice(parts) for _ in range(rng.randint(1, 6)))
        else:
            name = "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 8)))
        names.append(name)
    return names


def test_branch_policy_never_accepts_what_git_refuses(git: None) -> None:  # noqa: F811
    accepted = 0
    for name in _names(600):
        if not branch_ok(name):
            continue
        accepted += 1
        result = subprocess.run(
            [str(GIT), "check-ref-format", "--branch", name],
            capture_output=True,
            env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"},
            check=False,
        )
        assert result.returncode == 0, name
    assert accepted > 50
