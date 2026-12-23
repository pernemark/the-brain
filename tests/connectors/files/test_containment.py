"""Containment of every file system access under the root (``docs/work/M04-6.md`` criterion 4).

Each escape fixture has the canary file outside the root (``LEAK-CANARY-OUT-0``) whose content and
name must never appear in any result or exception. Races are driven deterministically by wrapping
the backend step just before the next one.
"""

from __future__ import annotations

import os
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_read
from brain.connectors.files.errors import ItemUnavailable
from brain.core.connector_api import ConnectorError, ItemRef, Source
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME, file_id, write

pytestmark = pytest.mark.anyio


def _no_canary(value: object) -> None:
    text = repr(value)
    assert OUTSIDE_NAME not in text
    assert OUTSIDE_CANARY.decode() not in text


async def _everything(src: Source) -> list[object]:
    """A full ``discover``, a full ``changes`` pass and a ``fetch`` of every listed item."""
    found: list[object] = []
    discovery = await support.discover(src, guard=False)
    found.append(discovery)
    changes, _, _ = await support.full_pass(src, guard=False)
    found.append(changes)
    for item in discovery.items:
        try:
            found.append(await support.fetch(src, item.ref, guard=False))
        except ConnectorError as error:
            found.append((error, error.args, error.__cause__, error.__context__))
    return found


async def _unavailable(src: Source, ref: ItemRef) -> None:
    with pytest.raises(ConnectorError) as raised:
        await support.fetch(src, ref, guard=False)
    _no_canary((raised.value, raised.value.args))
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


async def test_every_access_is_one_contained_call(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    write(root, "a/b/c.txt", b"deep")
    write(root, "top.md", b"top")
    os.symlink(outside, root / "a" / "out")
    os.symlink(outside / OUTSIDE_NAME, root / "file-link")
    os.mkfifo(root / "a" / "pipe")
    os.link(outside / OUTSIDE_NAME, root / "hard")
    found = await _everything(support.source(root))
    assert recorder.violations == []
    assert ("open", "/") in recorder.calls  # the root is opened one component at a time
    assert ("open", str(root)) not in recorder.calls
    # discover, the changes pass and fetch each read the two regular files, nothing else
    assert sorted(recorder.reopened) == [b"c.txt"] * 3 + [b"top.md"] * 3
    _no_canary(found)


def _loop(root: Path) -> None:
    os.symlink(root / "g", root / "f")
    os.symlink(root / "f", root / "g")


def _inside(root: Path) -> None:
    write(root, "inside.txt")
    os.symlink("inside.txt", root / "f")


SYMLINKS: dict[str, Callable[[Path, Path], None]] = {
    "file to outside": lambda r, o: os.symlink(o / OUTSIDE_NAME, r / "f"),
    "directory to outside": lambda r, o: os.symlink(o, r / "f"),
    "relative": lambda r, o: os.symlink(f"../outside/{OUTSIDE_NAME}", r / "f"),
    "dangling": lambda r, o: os.symlink(r / "nowhere", r / "f"),
    "loop": lambda r, o: _loop(r),
    "to a file inside": lambda r, o: _inside(r),
}


@pytest.mark.parametrize("make", SYMLINKS.values(), ids=SYMLINKS.keys())
async def test_a_symlink_is_never_followed(
    root: Path, outside: Path, recorder: OsRecorder, make: Callable[[Path, Path], None]
) -> None:
    make(root, outside)
    src = support.source(root)
    found = await _everything(src)
    listed = support.ids(found[0])  # type: ignore[arg-type]
    assert listed["f"] == (file_id(root / "f"), "skipped", "symlink")
    await _unavailable(src, ItemRef(file_id(root / "f"), "f"))
    await _unavailable(src, ItemRef(file_id(outside / OUTSIDE_NAME), "f"))
    assert recorder.violations == []
    assert b"f" not in recorder.reopened
    _no_canary(found)


async def test_a_symlink_in_the_middle_of_a_path(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    os.symlink(outside, root / "a")
    src = support.source(root)
    _no_canary(await _everything(src))
    await _unavailable(src, ItemRef(file_id(outside / OUTSIDE_NAME), f"a/{OUTSIDE_NAME}"))
    assert recorder.reads == []
    assert recorder.violations == []


async def test_a_hard_link_to_the_outside_is_never_read(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    os.link(outside / OUTSIDE_NAME, root / "hard")
    src = support.source(root)
    found = await _everything(src)
    assert support.ids(found[0])["hard"] == (file_id(root / "hard"), "skipped", "hard_link")  # type: ignore[arg-type]
    await _unavailable(src, ItemRef(file_id(root / "hard"), "hard"))
    assert recorder.reads == []
    _no_canary(found)


async def test_fifo_and_socket_are_never_opened(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(root / "pipe")
    monkeypatch.chdir(root)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("sock")
        src = support.source(root)
        found = await _everything(src)
        listed = support.ids(found[0])  # type: ignore[arg-type]
        assert listed["pipe"][1:] == ("skipped", "special_file")
        assert listed["sock"][1:] == ("skipped", "special_file")
        for name in ("pipe", "sock"):
            started = time.monotonic()
            await _unavailable(src, ItemRef(file_id(root / name), name))
            assert time.monotonic() - started < 5
    assert recorder.reads == []
    assert recorder.violations == []


async def test_a_fifo_swapped_in_for_a_listed_file(root: Path, recorder: OsRecorder) -> None:
    write(root, "f.txt", b"regular")
    src = support.source(root)
    item = (await support.discover(src, guard=False)).items[0]
    (root / "f.txt").unlink()
    os.mkfifo(root / "f.txt")
    started = time.monotonic()
    await _unavailable(src, item.ref)
    assert time.monotonic() - started < 5
    assert b"f.txt" in recorder.reopened  # once, by discover, when it was a regular file
    assert recorder.reopened.count(b"f.txt") == 1


async def test_a_character_device_is_never_opened(root: Path, recorder: OsRecorder) -> None:
    try:
        os.mknod(root / "null", stat.S_IFCHR | 0o600, os.makedev(1, 3))
    except PermissionError:
        pytest.skip("the test user may not create a character device here")
    src = support.source(root)
    found = await _everything(src)
    assert support.ids(found[0])["null"][1:] == ("skipped", "special_file")  # type: ignore[arg-type]
    await _unavailable(src, ItemRef(file_id(root / "null"), "null"))
    assert recorder.reads == []


async def test_a_directory_replaced_by_a_symlink_before_fetch(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    write(root, f"d/{OUTSIDE_NAME}", b"inside")
    src = support.source(root)
    item = (await support.discover(src)).items[0]
    os.rename(root / "d", root / "old")
    os.symlink(outside, root / "d")
    await _unavailable(src, item.ref)
    await _unavailable(src, ItemRef(file_id(outside / OUTSIDE_NAME), item.ref.path))
    assert recorder.violations == []


def _wrap(monkeypatch: pytest.MonkeyPatch, name: str, before: Callable[[], None]) -> None:
    original = getattr(local_read, name)

    def wrapped(*args: Any) -> Any:
        before()
        return original(*args)

    monkeypatch.setattr(local_read, name, wrapped)


async def test_a_file_replaced_by_a_fifo_between_open_and_reopen(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "f", b"regular")
    src = support.source(root)
    ref = ItemRef(file_id(root / "f"), "f")

    def swap() -> None:
        os.mkfifo(root / "fifo")
        os.rename(root / "fifo", root / "f")

    _wrap(monkeypatch, "reopen", swap)
    started = time.monotonic()
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, ref, guard=False)
    assert time.monotonic() - started < 5
    assert recorder.reads == []  # the identity check refused before any read
    assert recorder.violations == []


async def test_a_directory_moved_outside_during_the_read(
    root: Path, outside: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "d/f", b"moved away")
    src = support.source(root)
    ref = ItemRef(file_id(root / "d" / "f"), "d/f")
    _wrap(monkeypatch, "read_bounded", lambda: os.rename(root / "d", outside / "d"))
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, ref, guard=False)
    assert recorder.reads  # the content was read, then discarded by the re-check


async def test_two_files_swapped_between_changes_and_fetch(
    root: Path, recorder: OsRecorder
) -> None:
    write(root, "x", b"x content")
    write(root, "y", b"y content")
    src = support.source(root)
    found, _, _ = await support.full_pass(src)
    by_path = {c.path: c for c in found}
    os.rename(root / "x", root / "tmp")
    os.rename(root / "y", root / "x")
    os.rename(root / "tmp", root / "y")
    for path in ("x", "y"):
        with pytest.raises(ItemUnavailable):
            await support.fetch(src, by_path[path].ref, guard=False)
    assert recorder.violations == []


async def test_a_file_on_another_volume_is_refused(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``f`` shows another ``st_dev`` everywhere (listing, both descriptors, the re-check), as a
    file mounted over a name inside the root would: only the root-volume check refuses it."""
    write(root, "f", b"content")
    src = support.source(root)
    ref = ItemRef(file_id(root / "f"), "f")
    real_fstat, real_stat = recorder.fstat, recorder.stat

    class Moved:
        def __init__(self, status: os.stat_result) -> None:
            self._status = status

        def __getattr__(self, name: str) -> Any:
            value = getattr(self._status, name)
            return value + 1 if name == "st_dev" else value

    def fstat(fd: int) -> Any:
        status = real_fstat(fd)
        return Moved(status) if fd in recorder.path_fds or fd in recorder.read_fds else status

    def stat(path: Any, **kwargs: Any) -> Any:
        status = real_stat(path, **kwargs)
        return Moved(status) if path == b"f" else status

    monkeypatch.setattr(recorder, "fstat", fstat)
    monkeypatch.setattr(recorder, "stat", stat)
    with pytest.raises(ItemUnavailable):
        await support.fetch(src, ref, guard=False)
    assert recorder.reads == []
    listed = support.ids(await support.discover(src, guard=False))
    assert listed["f"][1:] == ("skipped", "other_filesystem")


async def test_a_hard_link_made_between_open_and_reopen(
    root: Path, outside: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "f", b"content")
    _wrap(monkeypatch, "reopen", lambda: os.link(root / "f", outside / "second"))
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef(file_id(root / "f"), "f"), guard=False)
    assert recorder.reads == []


async def test_a_hard_link_removed_between_open_and_reopen(
    root: Path, outside: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "f", b"content")
    os.link(root / "f", outside / "second")
    _wrap(monkeypatch, "reopen", lambda: (outside / "second").unlink())
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ItemRef(file_id(root / "f"), "f"), guard=False)
    assert recorder.reads == []
