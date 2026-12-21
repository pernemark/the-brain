"""What the walk lists and never opens (``docs/work/M04-6.md`` criterion 5).

One fixture tree holds every entry class. A directory on another volume and an unreadable
directory are simulated through the ``os`` recorder (a different ``st_dev`` in the listing; a
permission error when the directory is opened), so the test runs the same as root and as any user;
the depth and directory-size limits are monkeypatched to small values.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import backend, walk
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, write

pytestmark = pytest.mark.anyio


class OtherVolume:
    def __init__(self, status: os.stat_result) -> None:
        self._status = status

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._status, name)
        return value + 1 if name == "st_dev" else value


def _simulate(recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch) -> None:
    """``mnt`` lies on another volume; ``locked`` cannot be opened by the platform."""
    real_stat, real_open = recorder.stat, recorder.open

    def stat(path: Any, **kwargs: Any) -> Any:
        status = real_stat(path, **kwargs)
        return OtherVolume(status) if path == b"mnt" else status

    def opener(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == b"locked":
            raise PermissionError(errno.EACCES, "denied", "LEAK-CANARY-FS-locked")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(recorder, "stat", stat)
    monkeypatch.setattr(recorder, "open", opener)


def _tree(root: Path) -> None:
    write(root, "a.txt", b"a")
    write(root, "dir/b.txt", b"b")
    write(root, "hard1", b"linked")
    os.link(root / "hard1", root / "dir" / "hard2")
    os.symlink("a.txt", root / "link")
    os.mkfifo(root / "pipe")
    write(root, "mnt/inner.txt", b"never listed")
    write(root, "locked/inner.txt", b"never listed")
    write(root, "d1/d2/f2", b"depth two")
    write(root, "d1/d2/d3/f3", b"too deep")
    for index in range(11):  # over the patched limit of 10; the root holds 9 entries
        write(root, f"big/{index}", b"big")


async def test_every_entry_class(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tree(root)
    _simulate(recorder, monkeypatch)
    monkeypatch.setattr(walk, "MAX_DEPTH", 2)
    monkeypatch.setattr(backend, "MAX_DIRECTORY_ENTRIES", 10)
    result = await support.discover(support.source(root), guard=False)
    assert support.ids(result) == {
        "a.txt": (file_id(root / "a.txt"), "available", None),
        "big": (file_id(root / "big"), "skipped", "directory_too_large"),
        "d1/d2/d3": (file_id(root / "d1/d2/d3"), "skipped", "too_deep"),
        "d1/d2/f2": (file_id(root / "d1/d2/f2"), "available", None),
        "dir/b.txt": (file_id(root / "dir/b.txt"), "available", None),
        "dir/hard2": (file_id(root / "hard1"), "skipped", "hard_link"),  # first in walk order
        "link": (file_id(root / "link"), "skipped", "symlink"),
        "locked": (file_id(root / "locked"), "skipped", "unreadable_directory"),
        "mnt": (file_id(root / "mnt"), "skipped", "other_filesystem"),
        "pipe": (file_id(root / "pipe"), "skipped", "special_file"),
    }
    assert [c.external_id for c in result.collections] == ["share"]
    assert {i.collection_id for i in result.items} == {"share"}
    assert all(i.ref.source_revision for i in result.items)
    assert sorted(recorder.reopened) == [b"a.txt", b"b.txt", b"f2"]  # nothing skipped was read
    assert recorder.violations == []


async def test_the_depth_limit_is_inclusive(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(root, "1/2/3/f", b"x")
    monkeypatch.setattr(walk, "MAX_DEPTH", 3)
    listed = support.ids(await support.discover(support.source(root)))
    assert listed["1/2/3/f"][1] == "available"
    monkeypatch.setattr(walk, "MAX_DEPTH", 2)
    listed = support.ids(await support.discover(support.source(root)))
    assert listed["1/2/3"][1:] == ("skipped", "too_deep")
    assert "1/2/3/f" not in listed


async def test_the_real_limits() -> None:
    assert walk.MAX_DEPTH == 64
    assert backend.MAX_DIRECTORY_ENTRIES == 100_000
    assert walk.MAX_PATH_CHARS == 3968


async def test_walk_order_is_the_order_of_escaped_segments(root: Path) -> None:
    for name in ("b", "a", "a b", "a-b", "B", "é", "%x", "a.c"):
        write(root, f"{name}/f")
    result = await support.discover(support.source(root))
    paths = [str(i.ref.path) for i in result.items]
    assert paths == sorted(paths, key=lambda p: tuple(p.split("/")))
    assert len(paths) == 8
