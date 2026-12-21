"""Bounds of paths and reads (``docs/work/M04-6.md`` criterion 7)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_read
from brain.connectors.files.errors import ItemUnavailable
from brain.core.connector_api import ItemRef, ItemTooLarge
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, write

pytestmark = pytest.mark.anyio
LEVELS = 19  # 19 segments of 200 characters: a directory path of 3818 characters


def _deep(root: Path) -> list[str]:
    """A chain of directories built relative to descriptors (the absolute path is longer than
    the platform's PATH_MAX), with files whose paths are 3967 to 4074 characters long."""
    segments = [f"{level:02d}" + "d" * 198 for level in range(LEVELS)]
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for segment in segments:
            os.mkdir(segment, dir_fd=fd)
            inner = os.open(segment, os.O_RDONLY | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = inner
        for length in (148, 149, 150, 255):
            out = os.open("f" * length, os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=fd)
            os.write(out, b"deep")
            os.close(out)
    finally:
        os.close(fd)
    return segments


async def test_a_path_over_the_bound_is_never_visited(root: Path) -> None:
    segments = _deep(root)
    base = "/".join(segments)
    assert len(base) == 3818
    src = support.source(root, page_size=1)
    discovery = await support.discover(src)
    assert {i.reason for i in discovery.items} == {"link_too_long"}
    listed = {str(i.ref.path) for i in discovery.items}
    assert f"{base}/{'f' * 148}" in listed
    assert f"{base}/{'f' * 149}" in listed  # exactly 3968 characters
    assert len(f"{base}/{'f' * 149}") == 3968
    assert f"{base}/{'f' * 150}" not in listed
    assert f"{base}/{'f' * 255}" not in listed
    found, starts, final = await support.full_pass(src)
    assert {c.path for c in found} == listed
    for checkpoint in [*starts, final]:
        assert len(checkpoint.value) <= 4096
    # Such a path has no link within the contract's 2048 characters: listed, never fetched.
    deepest = next(c for c in found if c.path and c.path.endswith("f" * 149))
    assert str(deepest.source_revision).startswith("meta:")
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, deepest.ref, guard=False)


async def test_a_file_at_the_limit_is_read(root: Path) -> None:
    write(root, "limit.bin", b"x" * 1024)
    src = support.source(root, limit=1024)
    fetched = await support.fetch(src, ItemRef(file_id(root / "limit.bin"), "limit.bin"))
    assert len(fetched.content) == 1024


async def test_a_file_over_the_limit_is_never_read(root: Path, recorder: OsRecorder) -> None:
    write(root, "over.bin", b"x" * 1025)
    src = support.source(root, limit=1024)
    with pytest.raises(ItemTooLarge):
        await support.fetch(src, ItemRef(file_id(root / "over.bin"), "over.bin"), guard=False)
    assert recorder.reads == []
    (item,) = (await support.discover(src, guard=False)).items
    assert item.status == "available"
    assert str(item.ref.source_revision).startswith("meta:1025:")
    assert recorder.reads == []


def _before_read(monkeypatch: pytest.MonkeyPatch, step: Any) -> None:
    original = local_read.read_bounded

    def wrapped(fd: int, max_bytes: int) -> bytes:
        step()
        return original(fd, max_bytes)

    monkeypatch.setattr(local_read, "read_bounded", wrapped)


async def test_a_file_that_grows_during_the_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root, "grows.bin", b"x" * 1000)
    _before_read(monkeypatch, lambda: path.write_bytes(b"y" * 4096))
    src = support.source(root, limit=1024)
    with pytest.raises(ItemTooLarge):
        await support.fetch(src, ItemRef(file_id(path), "grows.bin"), guard=False)


async def test_a_file_rewritten_in_place_during_the_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = write(root, "torn.bin", b"a" * 512)
    os.utime(path, ns=(10**18, 10**18))  # an old mtime: the rewrite below changes it

    def rewrite() -> None:
        with open(path, "r+b") as handle:
            handle.write(b"b" * 512)

    _before_read(monkeypatch, rewrite)
    src = support.source(root, limit=1024)
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, ItemRef(file_id(path), "torn.bin"), guard=False)
    assert path.read_bytes() == b"b" * 512
    assert os.stat(path).st_size == 512


async def test_a_file_whose_status_changes_during_the_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``chmod`` during the read changes the ``ctime`` alone: the content is discarded."""
    path = write(root, "mode.bin", b"c" * 512)
    _before_read(monkeypatch, lambda: os.chmod(path, 0o600))
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef(file_id(path), "mode.bin"), guard=False)


class _Shifted:
    def __init__(self, status: os.stat_result, field: str) -> None:
        self._status = status
        self._field = field

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._status, name)
        return value + 1 if name == self._field else value


@pytest.mark.parametrize("field", ["st_size", "st_mtime_ns", "st_ctime_ns"])
async def test_each_field_of_the_torn_read_check(
    root: Path, monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """The status after the read differs from the one before in ``field`` alone."""
    path = write(root, "one.bin", b"d" * 64)
    original = local_read.check_reading
    calls: list[int] = []

    def check(fd: int, opened: os.stat_result) -> Any:
        status = original(fd, opened)
        calls.append(fd)
        return _Shifted(status, field) if len(calls) == 2 else status

    monkeypatch.setattr(local_read, "check_reading", check)
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef(file_id(path), "one.bin"), guard=False)
    assert len(calls) == 2
