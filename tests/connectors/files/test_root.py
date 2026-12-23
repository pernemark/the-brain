"""The root opened once per call, one component at a time (``docs/work/M04-6.md`` criteria 4
and 13).

A directory above the root exchanged for a symbolic link to another tree (``renameat2`` with
``RENAME_EXCHANGE``, as anyone who may write above the root can do) must never make a call list,
hash or return that tree: the canary beside it, a file of the same name as the share's own, never
appears in a result. The deterministic variants make the exchange at a fixed step through the
module seams; the race variant runs a real swapping thread against many calls, no patching.
"""

from __future__ import annotations

import asyncio
import ctypes
import errno
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_backend, local_fs, local_listing, scan_calc
from brain.connectors.files.backend import BackendFailure
from brain.connectors.files.errors import ItemUnavailable, RootUnavailable
from brain.core.connector_api import ConnectorError, ItemRef
from tests.connectors.files import support
from tests.connectors.files.support import open_fds, write

pytestmark = pytest.mark.anyio

INSIDE = b"share content"
CANARY = b"LEAK-CANARY-ANCESTOR-CONTENT"
RENAME_EXCHANGE = 2
AT_FDCWD = -100
ROUNDS = 300


@dataclass(frozen=True)
class Layout:
    ancestor: Path  # a directory above the root
    swapped: Path  # a symbolic link to the other tree, exchanged with ``ancestor``
    root: Path
    inside_ref: ItemRef
    outside_ref: ItemRef  # the other tree's file at the same path, by its own id


def _layout(tmp_path: Path) -> Layout:
    base = tmp_path.resolve()
    ancestor = base / "anc"
    root = ancestor / "share"
    write(root, "f", INSIDE)
    other = base / "other"
    write(other / "share", "f", CANARY)
    swapped = base / "swap"
    os.symlink(other, swapped)
    return Layout(
        ancestor,
        swapped,
        root,
        ItemRef(support.file_id(root / "f"), "f"),
        ItemRef(support.file_id(other / "share" / "f"), "f"),
    )


def _exchange(first: Path, second: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    exchanged = getattr(libc, "renameat2", None)
    if exchanged is not None:
        flags = RENAME_EXCHANGE
        if exchanged(AT_FDCWD, bytes(first), AT_FDCWD, bytes(second), flags) == 0:
            return
        if ctypes.get_errno() not in (errno.ENOSYS, errno.EINVAL):
            raise OSError(ctypes.get_errno(), "renameat2")
    parked = first.with_name("parked")  # no atomic exchange here: three renames
    os.rename(first, parked)
    os.rename(second, first)
    os.rename(parked, second)


def _no_canary(value: object) -> None:
    text = repr(value)
    assert CANARY.decode() not in text
    assert scan_calc.sha256_revision(CANARY) not in text


async def _outcome(call: Any) -> object:
    failure: ConnectorError | None = None
    try:
        return await call
    except ConnectorError as error:
        failure = error
    assert failure.__cause__ is None
    assert failure.__context__ is None
    return (type(failure).__name__, failure.args)


class Swap:
    """The exchange made at most once per call, undone after the call."""

    def __init__(self, layout: Layout) -> None:
        self.layout = layout
        self.swapped = False
        self.count = 0

    def swap(self) -> None:
        if not self.swapped:
            _exchange(self.layout.ancestor, self.layout.swapped)
            self.swapped = True
            self.count += 1

    def restore(self) -> None:
        if self.swapped:
            _exchange(self.layout.ancestor, self.layout.swapped)
            self.swapped = False


async def _every_call(layout: Layout, swap: Swap | None = None) -> list[object]:
    src = support.source(layout.root)
    calls = (
        lambda: support.discover(src, guard=False),
        lambda: support.changes(src, None, guard=False),
        lambda: support.fetch(src, layout.inside_ref, guard=False),
        lambda: support.fetch(src, layout.outside_ref, guard=False),
    )
    found: list[object] = []
    for call in calls:
        found.append(await _outcome(call()))
        if swap is not None:
            swap.restore()
    return found


def _after(monkeypatch: pytest.MonkeyPatch, module: Any, name: str, step: Any) -> None:
    original = getattr(module, name)

    def wrapped(*args: Any) -> Any:
        result = original(*args)
        step()
        return result

    monkeypatch.setattr(module, name, wrapped)


async def test_without_a_swap_every_call_sees_the_share(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    discovery, _, fetched, other = await _every_call(layout)
    assert support.ids(discovery)["f"][1] == "available"  # type: ignore[arg-type]
    assert fetched.content == INSIDE  # type: ignore[attr-defined]
    assert other == ("ItemUnavailable", ItemUnavailable().args)


async def test_an_ancestor_swapped_after_the_canonical_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exchange lands between the ``realpath`` check and the opening of the root: the
    component-wise open meets the symbolic link and the call has no root."""
    layout = _layout(tmp_path)
    swap = Swap(layout)
    _after(monkeypatch, local_backend, "parent_canonical", swap.swap)
    found = await _every_call(layout, swap)
    _no_canary(found)
    assert found[0] == ("RootUnavailable", RootUnavailable().args)
    assert found[1] == ("RootUnavailable", RootUnavailable().args)
    assert swap.count == 4


async def test_an_ancestor_swapped_after_the_root_is_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exchange lands after the root is open: every listing and read of the call still works
    from the share's own descriptor, never from the path again."""
    layout = _layout(tmp_path)
    swap = Swap(layout)
    _after(monkeypatch, local_fs, "open_root", swap.swap)
    discovery, batch, fetched, other = await _every_call(layout, swap)
    assert swap.count == 4
    _no_canary([discovery, batch, fetched, other])
    assert support.ids(discovery)["f"][1] == "available"  # type: ignore[arg-type]
    assert [c.source_revision for c in batch.changes] == [  # type: ignore[attr-defined]
        scan_calc.sha256_revision(INSIDE)
    ]
    assert fetched.content == INSIDE  # type: ignore[attr-defined]
    assert other == ("ItemUnavailable", ItemUnavailable().args)


def _swapper(layout: Layout, stop: threading.Event, swaps: list[int]) -> None:
    while not stop.is_set():
        _exchange(layout.ancestor, layout.swapped)
        swaps.append(1)
        time.sleep(0)
    if len(swaps) % 2:
        _exchange(layout.ancestor, layout.swapped)


async def test_an_ancestor_swapped_by_a_racing_thread(tmp_path: Path) -> None:
    """A real race, no patching: a thread exchanges the ancestor with the link as fast as it
    can while the calls run. Refusals with fixed text are fine; the canary never appears."""
    layout = _layout(tmp_path)
    stop = threading.Event()
    swaps: list[int] = []
    thread = threading.Thread(target=_swapper, args=(layout, stop, swaps), daemon=True)
    thread.start()
    outcomes: list[object] = []
    try:
        for _ in range(ROUNDS):
            found = await _every_call(layout)
            _no_canary(found)
            outcomes.extend(found)
    finally:
        stop.set()
        thread.join(10)
    assert not thread.is_alive()
    assert len(swaps) > ROUNDS  # the race really ran
    assert layout.ancestor.is_dir()
    assert not layout.ancestor.is_symlink()


async def test_realpath_failing_is_root_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``realpath`` may fail while the path changes; its ``OSError`` names the path and must not
    leave the connector."""
    layout = _layout(tmp_path)

    def failing(path: str) -> str:
        raise OSError(errno.EINVAL, "Invalid argument", path)

    monkeypatch.setattr(os.path, "realpath", failing)
    found = await _every_call(layout)
    assert found == [("RootUnavailable", RootUnavailable().args)] * 4
    assert str(layout.ancestor) not in repr(found)


async def test_a_cancelled_call_releases_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call is cancelled while its worker thread is opening the root; the descriptor the
    thread then opens is closed once it finishes. Deterministic: the test waits for a positive
    "root opened" signal, then for that very descriptor to be released (bounded poll)."""
    layout = _layout(tmp_path)
    started, gate, opened = threading.Event(), threading.Event(), threading.Event()
    roots: list[local_fs.Root] = []
    original = local_fs.open_root

    def slow(path: str) -> local_fs.Root:
        started.set()
        try:
            gate.wait(5)
            root = original(path)
            roots.append(root)
            return root
        finally:
            opened.set()

    monkeypatch.setattr(local_fs, "open_root", slow)
    before = open_fds()
    task = asyncio.ensure_future(support.discover(support.source(layout.root), guard=False))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    assert await asyncio.to_thread(opened.wait, 5)
    (root,) = roots
    for _ in range(500):
        if not _still_the_root(root):
            break
        await asyncio.sleep(0.01)
    assert not _still_the_root(root)
    assert open_fds() == before


def _still_the_root(root: local_fs.Root) -> bool:
    """Whether ``root.fd`` is still open on the root directory (not closed, not reused)."""
    try:
        status = os.fstat(root.fd)
    except OSError:
        return False
    return (status.st_dev, status.st_ino) == (root.dev, root.ino)


def test_a_descriptor_that_is_not_the_root_is_refused(tmp_path: Path) -> None:
    """A descriptor number reused after a cancelled call must not be taken for the root."""
    layout = _layout(tmp_path)
    root = local_fs.open_root(str(layout.root))
    other = os.open(layout.ancestor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert local_listing.list_directory(root, ()) != ()
        for wrong in (
            local_fs.Root(other, root.dev, root.ino, mnt=root.mnt),
            local_fs.Root(root.fd, root.dev + 1, root.ino, mnt=root.mnt),
        ):
            with pytest.raises(BackendFailure):
                local_listing.list_directory(wrong, ())
    finally:
        os.close(other)
        os.close(root.fd)


def test_the_root_is_opened_one_component_at_a_time(tmp_path: Path) -> None:
    layout = _layout(tmp_path)
    os.symlink(layout.ancestor, tmp_path.resolve() / "alias")
    with pytest.raises(BackendFailure):
        local_fs.open_root(str(tmp_path.resolve() / "alias" / "share"))
    with pytest.raises(BackendFailure):
        local_fs.open_root(str(layout.root / "f"))  # not a directory
    root = local_fs.open_root(str(layout.root))
    os.close(root.fd)
