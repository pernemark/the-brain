"""``discover`` (``docs/work/M04-6.md`` criterion 8, decision 9)."""

from __future__ import annotations

import errno
import hashlib
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import groups
from brain.connectors.files.backend import Entry, FileRead
from brain.connectors.files.errors import ListingFailed
from brain.connectors.files.local_backend import LocalBackend
from brain.core.connector_api import ItemDenied, ItemRef
from tests.connectors.files import support
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import file_id, is_root, write

pytestmark = pytest.mark.anyio


async def test_revisions_and_statuses(root: Path) -> None:
    write(root, "a.txt", b"alpha")
    write(root, "d/b.txt", b"beta")
    long_name = "\u00e9" * 127  # 254 bytes; 762 characters once percent-encoded
    write(root, f"{long_name}/{long_name}/{long_name}", b"no link")
    os.symlink("a.txt", root / "link")
    os.link(root / "d" / "b.txt", root / "hard")
    result = await support.discover(support.source(root, name="Synthetic share"))
    assert [(c.external_id, c.name) for c in result.collections] == [("share", "Synthetic share")]
    by_path = {i.ref.path: i for i in result.items}
    assert by_path["a.txt"].status == "available"
    assert by_path["a.txt"].ref.source_revision == "sha256:" + hashlib.sha256(b"alpha").hexdigest()
    too_long = by_path["/".join([long_name] * 3)]
    assert (too_long.status, too_long.reason) == ("skipped", "link_too_long")
    for item in result.items:
        if item.status == "skipped":
            assert str(item.ref.source_revision).startswith("meta:")
    assert {i.reason for i in result.items if i.status == "skipped"} == {
        "link_too_long",
        "symlink",
        "hard_link",
    }


async def test_an_unreadable_file_on_the_real_filesystem(root: Path) -> None:
    if is_root():
        pytest.skip("root reads a file whatever its mode")
    path = write(root, "locked.txt", b"locked")
    path.chmod(0)
    src = support.source(root)
    (item,) = (await support.discover(src)).items
    assert item.status == "available"
    assert str(item.ref.source_revision).startswith("meta:6:")
    with pytest.raises(ItemDenied):
        await support.fetch(src, item.ref)


async def test_an_unreadable_file(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same, simulated: the reopen for reading is denied (runs as root too)."""
    write(root, "locked.txt", b"locked")
    real_open = recorder.open

    def opener(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if type(path) is str and path.startswith("/proc/self/fd/"):
            raise PermissionError(errno.EACCES, "denied")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(recorder, "open", opener)
    src = support.source(root)
    (item,) = (await support.discover(src, guard=False)).items
    assert item.status == "available"
    assert str(item.ref.source_revision).startswith("meta:6:")
    with pytest.raises(ItemDenied):
        await support.fetch(src, item.ref, guard=False)


async def test_an_unreadable_directory_on_the_real_filesystem(root: Path) -> None:
    if is_root():
        pytest.skip("root lists a directory whatever its mode")
    write(root, "closed/inner.txt", b"hidden")
    (root / "closed").chmod(0)
    try:
        result = await support.discover(support.source(root))
    finally:
        (root / "closed").chmod(0o755)
    assert support.ids(result) == {
        "closed": (file_id(root / "closed"), "skipped", "unreadable_directory")
    }


async def test_another_listing_error_fails_the_whole_call(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "a.txt", b"a")
    write(root, "sub/b.txt", b"b")
    write(root, "z.txt", b"z")
    real_open = recorder.open

    def opener(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == b"sub":
            raise OSError(errno.EIO, "input/output error", "LEAK-CANARY-FS-sub")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(recorder, "open", opener)
    src = support.source(root)
    with pytest.raises(ListingFailed) as raised:
        await support.discover(src, guard=False)
    assert str(raised.value) == "the file share could not be listed"
    assert raised.value.__context__ is None
    with pytest.raises(ListingFailed):
        await support.changes(src, None, guard=False)


async def test_a_file_that_vanishes_is_omitted(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write(root, "a.txt", b"a")
    write(root, "b.txt", b"b")
    from brain.connectors.files import local_read

    original = local_read.open_path

    def vanish(scope: Any, parent: int, name: str, wanted: int, volume: Any) -> Any:
        if name == "a.txt":
            (root / "a.txt").unlink()
        return original(scope, parent, name, wanted, volume)

    monkeypatch.setattr(local_read, "open_path", vanish)
    result = await support.discover(support.source(root), guard=False)
    assert [i.ref.path for i in result.items] == ["b.txt"]


async def test_fetch_of_a_discovered_item(root: Path) -> None:
    write(root, "d/report.md", b"# synthetic")
    src = support.source(root)
    (item,) = (await support.discover(src)).items
    fetched = await support.fetch(src, ItemRef(item.ref.external_id, item.ref.path))
    assert fetched.source_revision == item.ref.source_revision


@pytest.mark.parametrize("group", [250, 1], ids=["one group", "a group each"])
async def test_an_id_met_twice_is_listed_once(
    root: Path, monkeypatch: pytest.MonkeyPatch, group: int
) -> None:
    """Which entry wins, in the order of the walk (``docs/work/M12-73.md``, amendment of
    2026-12-24): the first one, but one that is available before one that is skipped. The ids that
    the names give are those of a server on which two volumes use the same numbers."""
    monkeypatch.setattr(groups, "SIZE", group)
    numbers = {
        "a-first": 11,
        "b-first": 12,
        "c-skipped": 13,
        "d-skipped": 14,
        "x/a-second": 11,
        "x/b-skipped": 12,
        "x/c-available": 13,
        "x/d-skipped": 14,
    }
    for name in numbers:
        path = write(root, name, name.encode())
        if name.endswith("-skipped"):
            os.link(path, root.parent / name.replace("/", "-"))  # a hard link
    listing, reading = LocalBackend.list_directory, LocalBackend.read_file

    async def list_directory(share: LocalBackend, path: tuple[str, ...]) -> tuple[Entry, ...]:
        found = await listing(share, path)
        return tuple(
            replace(e, file_id=numbers.get("/".join((*path, e.name)), e.file_id)) for e in found
        )

    async def read_file(share: LocalBackend, path: Any, number: int, limit: int) -> FileRead:
        real = os.lstat(root.joinpath(*path)).st_ino
        found = await reading(share, path, real, limit)
        return replace(found, entry=replace(found.entry, file_id=number))

    monkeypatch.setattr(LocalBackend, "list_directory", list_directory)
    monkeypatch.setattr(LocalBackend, "read_file", read_file)
    result = await support.discover(support.source(root), guard=False)
    assert [(i.ref.external_id, i.ref.path, i.status) for i in result.items] == [
        ("fid:11", "a-first", "available"),
        ("fid:12", "b-first", "available"),
        ("fid:13", "x/c-available", "available"),
        ("fid:14", "d-skipped", "skipped"),
    ]
