"""What ends a file's leftovers (M07-16 decision 3): which processes count, and the emptying of
directories. The killing itself needs a PID namespace (``test_office_container``).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from brain.extraction import office_sweep


def status(state: str, *users: int) -> str:
    ids = "\t".join(str(user) for user in users)
    return f"Name:\tx\nState:\t{state} (words)\nPid:\t9\nUid:\t{ids}\n"


@pytest.mark.parametrize(
    ("text", "left"),
    [
        (status("S", 7, 7, 7, 7), True),
        (status("R", 8, 8, 8, 8), True),
        (status("T", 7, 0, 0, 0), True),  # a set-user-id program it started
        (status("D", 0, 0, 0, 7), True),
        (status("S", 0, 0, 0, 0), False),
        (status("Z", 7, 7, 7, 7), False),
        (status("X", 7, 7, 7, 7), False),
    ],
)
def test_which_processes_are_left(text: str, left: bool) -> None:
    assert office_sweep.is_left(text, {7, 8}) is left


def test_only_the_first_process_ends_the_others() -> None:
    """Anywhere else it would kill what runs on the machine."""
    with pytest.raises(RuntimeError):
        office_sweep.end_others({0})


def test_the_directories_are_emptied_and_no_link_is_followed(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file").write_text("x")
    writable = tmp_path / "writable"
    writable.mkdir()
    (writable / "file").write_text("x")
    (writable / "link").symlink_to(kept)
    (writable / "dangling").symlink_to(tmp_path / "nothing")
    deep = writable / "a" / "b"
    deep.mkdir(parents=True)
    (deep / "inner").symlink_to(kept)
    (deep / "file").write_text("x")
    deep.chmod(0)
    (writable / "a").chmod(0)

    assert office_sweep.empty((str(writable), str(tmp_path / "absent"))) is True

    assert list(writable.iterdir()) == []
    assert (kept / "file").read_text() == "x"


def test_what_cannot_be_removed_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "file").write_text("x")
    monkeypatch.setattr(os, "unlink", lambda path: None)
    assert office_sweep.empty((str(tmp_path),)) is False


def test_all_that_a_read_only_container_can_write_is_named() -> None:
    assert office_sweep.WRITABLE == ("/tmp", "/dev/shm")
