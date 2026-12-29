"""What ends a file's leftovers (M07-16 decision 3): which processes count, and the emptying of
directories. The killing itself needs a PID namespace (``test_office_container``).
"""

from __future__ import annotations

import os
import signal
import stat
from pathlib import Path

import pytest

from brain.extraction import office_sweep


def status(state: str, *users: int, threads: int = 1) -> str:
    ids = "\t".join(str(user) for user in users)
    return f"Name:\tx\nState:\t{state} (words)\nPid:\t9\nUid:\t{ids}\nThreads:\t{threads}\n"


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
        (status("Z", 7, 7, 7, 7, threads=2), True),  # only its main thread has ended
        (status("Z", 0, 0, 0, 0, threads=2), False),
    ],
)
def test_which_processes_are_left(text: str, left: bool) -> None:
    assert office_sweep.is_left(text, {7, 8}) is left


def test_only_the_first_process_ends_the_others() -> None:
    """Anywhere else it would kill what runs on the machine."""
    with pytest.raises(RuntimeError):
        office_sweep.end_others({0})


def test_the_signal_goes_out_before_the_first_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """Also when a look would find nothing. Nothing real is signalled or waited for."""
    done: list[str] = []

    def look(users: object) -> list[int]:
        done.append("look")
        return []

    monkeypatch.setattr(office_sweep, "is_first_process", lambda: True)
    monkeypatch.setattr(office_sweep, "_left", look)
    monkeypatch.setattr(office_sweep, "_reap", lambda: None)
    monkeypatch.setattr(os, "kill", lambda pid, number: done.append(f"kill {pid} {number}"))

    assert office_sweep.end_others({7}) is True
    assert done == [f"kill -1 {signal.SIGKILL}", "look"]


def test_a_tree_too_deep_for_recursion_and_for_a_path_is_removed(tmp_path: Path) -> None:
    here = os.open(tmp_path, os.O_RDONLY)
    for _ in range(3000):
        os.mkdir("d" * 3, dir_fd=here)
        below = os.open("d" * 3, os.O_RDONLY, dir_fd=here)
        os.close(here)
        here = below
    os.close(os.open("file", os.O_CREAT | os.O_WRONLY, 0o600, dir_fd=here))
    os.close(here)

    assert office_sweep.empty((str(tmp_path),)) is True
    assert list(tmp_path.iterdir()) == []


def test_the_directories_are_emptied_and_no_link_is_followed(tmp_path: Path) -> None:
    kept = tmp_path / "kept"
    kept.mkdir()
    (kept / "file").write_text("x")
    kept.chmod(0o750)  # not the mode that the sweep gives a directory of its own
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
    assert stat.S_IMODE(kept.stat().st_mode) == 0o750


def test_what_cannot_be_removed_is_said(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "file").write_text("x")
    monkeypatch.setattr(os, "unlink", lambda path, dir_fd=None: None)
    assert office_sweep.empty((str(tmp_path),)) is False


def test_all_that_a_read_only_container_can_write_is_named() -> None:
    assert office_sweep.WRITABLE == ("/tmp", "/dev/shm")
