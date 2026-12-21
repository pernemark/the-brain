"""Containment of escaped names and of the post-read re-lookup (``docs/work/M04-6.md`` criterion 4).

The reversible escape round-trips any raw name, ``../`` and ``a/b`` included; such a decoded name
must never be opened as a path. The re-lookup after the read must refuse the content when any
segment of the path, first, middle or last, names another inode than the one the read used, even
though the path still resolves (a swap, not a removal). Races are driven by wrapping the backend
step just before the next one; every fixture is synthetic.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME, file_id, write

from brain.connectors.files import local_read, names_policy
from brain.connectors.files.backend import Vanished, open_backend
from brain.connectors.files.errors import ItemUnavailable
from brain.core.connector_api import ConnectorError, ItemRef

pytestmark = pytest.mark.anyio


def _wrap(monkeypatch: pytest.MonkeyPatch, name: str, before: Callable[[], None]) -> None:
    original = getattr(local_read, name)
    done: list[bool] = []

    def wrapped(*args: Any) -> Any:
        if not done:
            done.append(True)
            before()
        return original(*args)

    monkeypatch.setattr(local_read, name, wrapped)


async def _refused(root: Path, ref: ItemRef) -> None:
    with pytest.raises(ItemUnavailable) as raised:
        await support.fetch(support.source(root), ref, guard=False)
    text = repr((raised.value, raised.value.args))
    assert OUTSIDE_NAME not in text
    assert OUTSIDE_CANARY.decode() not in text


def test_the_escape_round_trips_a_slash() -> None:
    """The premise: ``../`` and ``a/b`` are valid escaped segments that decode back."""
    for name in (f"../outside/{OUTSIDE_NAME}", "a/f", ".."):
        segment = names_policy.encode(name)
        assert "/" not in segment
        assert names_policy.decode(segment) == name


async def test_a_decoded_slash_never_opens_a_path(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    write(root, "a/f", b"inside content")
    escape = names_policy.encode(f"../{outside.name}/{OUTSIDE_NAME}")
    joined = names_policy.encode("a/f")
    await _refused(root, ItemRef(file_id(outside / OUTSIDE_NAME), escape))
    await _refused(root, ItemRef(file_id(root / "a" / "f"), joined))
    await _refused(root, ItemRef(file_id(root / "a" / "f"), f"a/{names_policy.encode('../a/f')}"))
    assert recorder.reads == []
    assert recorder.violations == []
    # the two-segment form of the same file is read: the refusal is the slash, nothing else
    item = await support.fetch(support.source(root), ItemRef(file_id(root / "a" / "f"), "a/f"))
    assert item.content == b"inside content"


async def test_a_decoded_slash_never_lists_a_path(root: Path, outside: Path) -> None:
    write(root, "a/sub/g", b"inside")
    async with open_backend(support.source(root)) as backend:
        assert [e.name for e in await backend.list_directory(("a", "sub"))] == ["g"]
        for path in (("a/sub",), (f"../{outside.name}",), ("a", "../a")):
            with pytest.raises(Vanished):
                await backend.list_directory(path)


def _swap_directory(root: Path, rel: str) -> Callable[[], None]:
    """``rel`` moved aside inside the root and a fresh copy of its file made at the same path."""

    def swap() -> None:
        os.rename(root / rel, root / f"{rel}.old")
        write(root, "a/b/f", b"swapped in")

    return swap


def _swap_file(root: Path) -> Callable[[], None]:
    def swap() -> None:
        os.rename(root / "a/b/f", root / "a/b/f.old")
        write(root, "a/b/f", b"swapped in")

    return swap


@pytest.mark.parametrize("segment", ["first", "middle", "last"])
async def test_a_segment_swapped_for_another_inode_is_refused(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, segment: str
) -> None:
    """The path still resolves after the swap, to a new file, so only the identity comparison of
    the re-lookup refuses: the bytes read are those of the file moved aside."""
    write(root, "a/b/f", b"original")
    ref = ItemRef(file_id(root / "a/b/f"), "a/b/f")
    if segment == "last":
        # before the first identity check on the reading descriptor, so the times it records
        # already include the rename and the torn-read check cannot be what refuses
        _wrap(monkeypatch, "reopen", _swap_file(root))
    else:
        _wrap(
            monkeypatch, "read_bounded", _swap_directory(root, "a" if segment == "first" else "a/b")
        )
    with pytest.raises(ItemUnavailable):
        await support.fetch(support.source(root), ref, guard=False)
    assert recorder.reads  # the content was read, then discarded by the re-lookup
    assert recorder.violations == []


async def test_without_a_swap_the_same_steps_read(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for the swap tests: the wrapped steps alone change nothing."""
    write(root, "a/b/f", b"original")
    _wrap(monkeypatch, "reopen", lambda: None)
    _wrap(monkeypatch, "read_bounded", lambda: None)
    item = await support.fetch(support.source(root), ItemRef(file_id(root / "a/b/f"), "a/b/f"))
    assert item.content == b"original"


class _OtherVolume:
    def __init__(self, status: os.stat_result) -> None:
        self._status = status

    def __getattr__(self, name: str) -> Any:
        value = getattr(self._status, name)
        return value + 1 if name == "st_dev" else value


async def test_a_directory_on_another_volume_when_opened_is_refused(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``d`` lists on the root's volume (so the walk enters it) but its opened descriptor shows
    another one, as a file system mounted over ``d`` after the listing would: only the check
    in ``open_dir`` refuses it."""
    write(root, "d/f", b"behind a mount")
    write(root, "top", b"top")
    ref = ItemRef(file_id(root / "d" / "f"), "d/f")
    real_open, real_fstat, real_close = recorder.open, recorder.fstat, recorder.close
    mounted: set[int] = set()

    def opening(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        fd = real_open(path, flags, mode, dir_fd=dir_fd)
        if path == b"d" and flags & os.O_DIRECTORY:
            mounted.add(fd)
        return fd

    def fstat(fd: int) -> Any:
        status = real_fstat(fd)
        return _OtherVolume(status) if fd in mounted else status

    monkeypatch.setattr(recorder, "open", opening)

    def close(fd: int) -> None:
        mounted.discard(fd)  # a later descriptor with the same number is not ``d``
        real_close(fd)

    monkeypatch.setattr(recorder, "fstat", fstat)
    monkeypatch.setattr(recorder, "close", close)
    with pytest.raises(ConnectorError):
        await support.fetch(support.source(root), ref, guard=False)
    async with open_backend(support.source(root)) as backend:
        with pytest.raises(Vanished):
            await backend.list_directory(("d",))
    listed = support.ids(await support.discover(support.source(root), guard=False))
    assert set(listed) == {"top"}  # d is omitted (as if it vanished), nothing below it is listed
    assert recorder.reads.count(b"f") == 0


@pytest.mark.parametrize("link", ["file", "directory"])
async def test_no_follow_alone_refuses_a_symlink(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch, link: str
) -> None:
    """With the re-lookup after the read switched off, ``O_NOFOLLOW`` on the last name
    (``O_PATH``) and on each directory still refuses a symbolic link to the outside canary,
    asked for by the canary's own id."""
    monkeypatch.setattr(local_read, "recheck", lambda *args: None)
    canary = file_id(outside / OUTSIDE_NAME)
    if link == "file":
        os.symlink(outside / OUTSIDE_NAME, root / "f")
        ref = ItemRef(canary, "f")
    else:
        os.symlink(outside, root / "a")
        ref = ItemRef(canary, f"a/{OUTSIDE_NAME}")
    await _refused(root, ref)
