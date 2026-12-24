"""Every descriptor is closed before a method returns (``docs/work/M04-6.md`` criterion 4, and
``docs/work/M04-7.md`` criterion 4 for ``permissions``).

The count of entries in ``/proc/self/fd`` is the same before and after each method, on success,
on each error path, and after a cancelled ``fetch`` or ``permissions`` once its worker thread has
finished.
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

from brain.connectors.files import FileShareConnector, local_access, local_proc, local_read
from brain.connectors.files.backend import BackendFailure, Unreadable
from brain.connectors.files.errors import ListingFailed
from brain.core.connector_api import ConnectorError, ItemRef, PermissionUnknown
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, open_fds, write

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


# --- permissions (M04-7) -----------------------------------------------------------------

HOST = "share.test"


async def test_permissions_success_closes_everything(root: Path) -> None:
    support.needs_known_evidence()
    write(root, "a/b/c.txt", b"content")
    src = support.source(root, principal_host=HOST)
    ref = ItemRef(file_id(root / "a" / "b" / "c.txt"), "a/b/c.txt")
    before = open_fds()
    evidence = await FileShareConnector().permissions(src, ref)
    assert evidence.principals
    assert open_fds() == before


async def test_permissions_error_paths_close_everything(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "a/b/c.txt", b"content")
    os.symlink(outside, root / "link")
    os.mkfifo(root / "pipe")
    os.link(root / "a" / "b" / "c.txt", root / "hard")
    src = support.source(root, principal_host=HOST)
    connector = FileShareConnector()
    deep = file_id(root / "a" / "b" / "c.txt")
    refs = [
        ItemRef(deep, "a/b/c.txt"),  # a hard link now
        ItemRef(deep, "link/c.txt"),  # through a symlink
        ItemRef(file_id(root / "pipe"), "pipe"),  # a FIFO
        ItemRef(deep, "a/missing"),  # vanished
        ItemRef(deep, "a/b"),  # a directory
        ItemRef(file_id(root / "a"), "a/b/c.txt/x"),  # below a file
    ]

    async def unknown(ref: ItemRef, source: Any = src) -> None:
        before = open_fds()
        with pytest.raises(PermissionUnknown):
            await connector.permissions(source, ref)
        assert open_fds() == before

    for ref in refs:
        await unknown(ref)
    os.unlink(root / "hard")
    good = ItemRef(deep, "a/b/c.txt")
    await unknown(good, support.source(root / "missing", principal_host=HOST))
    # Failures after the nodes were opened: an attribute read, a /proc read, the re-lookups.
    failures: list[tuple[Any, str, Any]] = [
        (local_access, "get_attribute", Unreadable),
        (local_access, "list_attributes", BackendFailure),
        (local_proc, "mount_id", BackendFailure),
        (local_proc, "mountinfo", BackendFailure),
        (local_access, "recheck", BackendFailure),
        (local_access, "recheck_chain", BackendFailure),
    ]
    for module, name, error in failures:
        with monkeypatch.context() as patch:

            def fail(*_: object, error: Any = error) -> Any:
                raise error

            patch.setattr(module, name, fail)
            await unknown(good)


async def test_a_cancelled_permissions_closes_everything(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "d/f.txt", b"content")
    src = support.source(root, principal_host=HOST)
    ref = ItemRef(file_id(root / "d" / "f.txt"), "d/f.txt")
    entered = threading.Event()
    release = threading.Event()
    original = local_proc.mountinfo

    def blocking() -> str | None:
        entered.set()
        release.wait(5)
        return original()

    monkeypatch.setattr(local_proc, "mountinfo", blocking)
    before = open_fds()
    async with anyio.create_task_group() as group:
        group.start_soon(FileShareConnector().permissions, src, ref)
        while not entered.is_set():
            await anyio.sleep(0.01)
        assert open_fds() > before  # the worker holds the chain, the directory and the file
        group.cancel_scope.cancel()
    release.set()
    with anyio.fail_after(5):
        while open_fds() != before:
            await anyio.sleep(0.01)
    assert open_fds() == before
