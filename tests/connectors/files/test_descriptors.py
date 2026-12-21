"""Every descriptor is closed before a method returns (``docs/work/M04-6.md`` criterion 4).

The count of entries in ``/proc/self/fd`` is the same before and after each method, on success,
on each error path, and after a cancelled ``fetch`` once its worker thread has finished.
"""

from __future__ import annotations

import contextlib
import errno
import os
import threading
from pathlib import Path
from typing import Any

import anyio
import pytest
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, open_fds, write

from brain.connectors.files import FileShareConnector, local_read
from brain.connectors.files.backend import BackendFailure
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import ConnectorError, ItemRef

pytestmark = pytest.mark.anyio


async def _same_count(call: Any) -> None:
    before = open_fds()
    with contextlib.suppress(ConnectorError):
        await call()
    assert open_fds() == before


async def test_success_paths_close_everything(root: Path) -> None:
    write(root, "a/b/c.txt", b"content")
    write(root, "top.txt", b"content")
    src = support.source(root)
    connector = FileShareConnector()
    ref = ItemRef(file_id(root / "a" / "b" / "c.txt"), "a/b/c.txt")
    await _same_count(lambda: connector.discover(src))
    await _same_count(lambda: connector.changes(src, None))
    await _same_count(lambda: connector.fetch(src, ref))


async def test_error_paths_close_everything(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "a/b/c.txt", b"content")
    write(root, "big.txt", b"x" * 100)
    os.symlink(outside, root / "link")
    os.mkfifo(root / "pipe")
    os.link(root / "a" / "b" / "c.txt", root / "hard")
    src = support.source(root, limit=10)
    connector = FileShareConnector()
    deep = file_id(root / "a" / "b" / "c.txt")
    refs = [
        ItemRef(deep, "a/b/c.txt"),  # a hard link now
        ItemRef(file_id(root / "big.txt"), "big.txt"),  # too large
        ItemRef(deep, "link/c.txt"),  # through a symlink
        ItemRef(file_id(root / "pipe"), "pipe"),  # a FIFO
        ItemRef(deep, "a/missing"),  # vanished
        ItemRef(deep, "a/b"),  # a directory
    ]
    for ref in refs:
        await _same_count(lambda ref=ref: connector.fetch(src, ref))
    await _same_count(lambda: connector.discover(src))
    await _same_count(lambda: connector.changes(src, None))
    # A failure in the middle of a read: after the file and the directories were opened.
    write(root, "x.txt", b"small")

    def fail(fd: int, max_bytes: int) -> bytes:
        raise BackendFailure

    monkeypatch.setattr(local_read, "read_bounded", fail)
    await _same_count(lambda: connector.fetch(src, ItemRef(file_id(root / "x.txt"), "x.txt")))
    await _same_count(lambda: connector.discover(src))
    # A missing root.
    missing = support.source(root / "missing")
    await _same_count(lambda: connector.discover(missing))
    await _same_count(lambda: connector.changes(missing, None))
    await _same_count(lambda: connector.fetch(missing, refs[0]))


async def test_listing_errors_close_everything(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A directory that cannot be opened, and a lookup that fails inside an opened directory."""
    write(root, "a/b/locked/c.txt", b"content")
    write(root, "a/b/broken/d.txt", b"content")
    real_open, real_stat = recorder.open, recorder.stat

    def opener(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == b"locked":
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    def stat(path: Any, **kwargs: Any) -> Any:
        if path == b"d.txt":
            raise OSError(errno.EIO, "input/output error")
        return real_stat(path, **kwargs)

    monkeypatch.setattr(recorder, "open", opener)
    monkeypatch.setattr(recorder, "stat", stat)
    connector = FileShareConnector()
    src = support.source(root)
    await _same_count(lambda: connector.discover(src))
    await _same_count(lambda: connector.changes(src, None))
    with pytest.raises(ListingFailed):
        await connector.discover(src)


async def test_a_cancelled_fetch_closes_everything(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "d/f.txt", b"content")
    src = support.source(root)
    ref = ItemRef(file_id(root / "d" / "f.txt"), "d/f.txt")
    entered = threading.Event()
    release = threading.Event()
    original = local_read.read_bounded

    def blocking(fd: int, max_bytes: int) -> bytes:
        entered.set()
        release.wait(5)
        return original(fd, max_bytes)

    monkeypatch.setattr(local_read, "read_bounded", blocking)
    before = open_fds()
    async with anyio.create_task_group() as group:
        group.start_soon(FileShareConnector().fetch, src, ref)
        while not entered.is_set():
            await anyio.sleep(0.01)
        assert open_fds() > before  # the worker holds the root, the directory and the file
        group.cancel_scope.cancel()
    release.set()
    with anyio.fail_after(5):
        while open_fds() != before:
            await anyio.sleep(0.01)
    assert open_fds() == before
