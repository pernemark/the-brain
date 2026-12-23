"""Nothing on another mount than the root's is listed, read or used as evidence, whatever its
``st_dev`` (``docs/work/M04-21.md``, criteria 1 to 5 and the amendment).

A bind mount needs privileges, so ``mount_seam`` gives chosen inodes another mount id or none; one
case makes real bind mounts in a user and mount namespace where it can. Synthetic trees only.
"""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_fs, local_listing, mount_calc
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    ShareBackend,
    Unreadable,
    Vanished,
    open_backend,
)
from brain.connectors.files.errors import ListingFailed, RootUnavailable
from brain.core.connector_api import Source
from tests.connectors.files import support
from tests.connectors.files.mount_seam import (
    OTHER_IDS,
    OTHER_MOUNT,
    OTHER_NAMES,
    MountSeam,
    before_open,
    failing,
)
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import Clock, Passes, file_id, open_fds, write

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-BELOW.txt"
OTHER = ("skipped", "other_filesystem")
REPOSITORY = Path(__file__).resolve().parents[3]
other_mounts = pytest.mark.parametrize("other", OTHER_IDS, ids=OTHER_NAMES)


@pytest.fixture
def seam(monkeypatch: pytest.MonkeyPatch) -> MountSeam:
    return MountSeam(monkeypatch)


def _tree(root: Path) -> None:
    write(root, "a.txt", b"a")
    write(root, f"sub/{CANARY}", b"LEAK-CANARY")
    write(root, f"sub/deep/{CANARY}", b"LEAK-CANARY")


def _inode(path: Path) -> int:
    return os.lstat(path).st_ino


async def _listed(src: Source) -> dict[str, tuple[str, str | None]]:
    found = support.ids(await support.discover(src, guard=False))
    return {path: (status, reason) for path, (_, status, reason) in found.items()}


async def _entries(src: Source, path: tuple[str, ...] = ()) -> dict[str, Entry]:
    async with open_backend(src) as backend:
        return {entry.name: entry for entry in await backend.list_directory(path)}


async def _stat(src: Source, *path: str) -> Entry:
    async with open_backend(src) as backend:
        return await backend.stat_path(path)


async def _all_refused(
    src: Source, error: type[BackendError], calls: list[Callable[[ShareBackend], Awaitable[Any]]]
) -> None:
    for call in calls:
        async with open_backend(src) as backend:
            with pytest.raises(error) as raised:
                await call(backend)
            assert type(raised.value) is error
            assert raised.value.__context__ is None


# --- the comparison (pure) ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("expected", "found", "same"),
    [(5, 5, True), (5, 6, False), (5, None, False), (None, 5, False), (None, None, False)],
)
def test_same_mount(expected: int | None, found: int | None, same: bool) -> None:
    assert mount_calc.same_mount(expected, found) is same


# --- a directory (criterion 1) ------------------------------------------------------------


@other_mounts
async def test_a_directory_on_another_mount_is_not_entered(
    root: Path, recorder: OsRecorder, seam: MountSeam, other: int | None
) -> None:
    _tree(root)
    before = open_fds()
    assert (await _listed(support.source(root)))[f"sub/{CANARY}"] == ("available", None)
    seam.put(root / "sub", other)
    src = support.source(root)
    assert await _listed(src) == {"a.txt": ("available", None), "sub": OTHER}
    assert [c.path for c in (await support.full_pass(src))[0]] == ["a.txt"]
    assert recorder.violations == []
    assert recorder.opened == set()
    assert open_fds() == before


def _through(root: Path, path: tuple[str, ...]) -> list[Callable[[ShareBackend], Awaitable[Any]]]:
    """The four methods on the directory ``path`` or the canary in it."""
    file = (*path, CANARY)
    inode = _inode(root.joinpath(*file))
    return [
        lambda b: b.list_directory(path),
        lambda b: b.read_file(file, inode, 100),
        lambda b: b.access(file, inode),
        lambda b: b.stat_path(file),
    ]


@other_mounts
async def test_a_path_through_another_mount_is_refused(
    root: Path, seam: MountSeam, other: int | None
) -> None:
    _tree(root)
    seam.put(root / "sub", other)
    for path in (("sub",), ("sub", "deep")):
        await _all_refused(support.source(root), Vanished, _through(root, path))


@other_mounts
async def test_known_files_below_a_directory_on_another_mount(
    root: Path, clock: Clock, seam: MountSeam, other: int | None
) -> None:
    _tree(root)
    passes = Passes(support.source(root), clock)
    assert len(await passes.run()) == 3
    seam.put(root / "sub", other)
    found = await passes.run()
    expected = {file_id(root / "sub" / CANARY), file_id(root / "sub" / "deep" / CANARY)}
    assert [c.kind for c in found] == ["deleted", "deleted"]
    assert {c.external_id for c in found} == expected
    assert await passes.run() == []


# --- a file (criterion 2) -----------------------------------------------------------------


@other_mounts
async def test_a_file_on_another_mount_is_refused(
    root: Path, seam: MountSeam, other: int | None
) -> None:
    write(root, "a.txt", b"a")
    path = write(root, CANARY, b"LEAK-CANARY")
    seam.put(path, other)
    src = support.source(root)
    inode = _inode(path)
    await _all_refused(
        src,
        Vanished,
        [lambda b: b.read_file((CANARY,), inode, 100), lambda b: b.access((CANARY,), inode)],
    )
    assert not (await _entries(src))[CANARY].same_volume
    assert not (await _stat(src, CANARY)).same_volume
    assert (await _entries(src))["a.txt"].same_volume
    assert (await _stat(src, "a.txt")).same_volume
    assert await _listed(src) == {"a.txt": ("available", None), CANARY: OTHER}
    assert [c.path for c in (await support.full_pass(src))[0]] == ["a.txt"]


LONG_BASE = "https://files.example.test/" + "a" * 2000 + "/"


@pytest.mark.parametrize("why", ["too large", "link too long"])
@other_mounts
async def test_a_file_whose_revision_needs_no_read(
    root: Path, clock: Clock, seam: MountSeam, other: int | None, why: str
) -> None:
    path = write(root, "f" * 60, b"x" * 50)
    if why == "too large":
        src = support.source(root, limit=10)
    else:
        src = support.source(root, base_url=LONG_BASE)
    passes = Passes(src, clock)
    (first,) = await passes.run()
    assert first.source_revision is not None
    assert first.source_revision.startswith("meta:")
    seam.put(path, other)
    assert [(c.kind, c.external_id) for c in await passes.run()] == [("deleted", file_id(path))]
    assert await passes.run() == []
    assert await _listed(src) == {path.name: OTHER}


# --- the root (criterion 3) ---------------------------------------------------------------


async def test_a_root_whose_mount_id_cannot_be_read(root: Path, seam: MountSeam) -> None:
    write(root, "a.txt")
    seam.put(root, None)
    before = open_fds()
    with pytest.raises(BackendFailure):
        local_fs.open_root(str(root))
    assert open_fds() == before
    with pytest.raises(RootUnavailable):
        await support.discover(support.source(root), guard=False)


@other_mounts
async def test_a_root_whose_mount_id_changes_between_calls(
    root: Path, seam: MountSeam, other: int | None
) -> None:
    path = write(root, "a.txt")
    async with open_backend(support.source(root)) as backend:
        assert len(await backend.list_directory(())) == 1
        # everything in the root moves with it: only the root's own check can refuse
        seam.put(root, other)
        seam.put(path, other)
        for call in (
            lambda: backend.list_directory(()),
            lambda: backend.stat_path(("a.txt",)),
            lambda: backend.read_file(("a.txt",), _inode(path), 100),
            lambda: backend.access(("a.txt",), _inode(path)),
        ):
            with pytest.raises(BackendFailure):
                await call()


# --- races (criterion 4) ------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["directory", "file", "file to directory", "file to link"])
async def test_an_entry_replaced_between_its_lookup_and_its_open(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    write(root, "a.txt", b"a")
    victim = root / "victim"
    aside = root.parent / "aside"
    if kind == "directory":
        victim.mkdir()
    else:
        victim.write_bytes(b"first")

    def swap() -> None:
        os.rename(victim, aside)
        if kind in ("directory", "file to directory"):
            victim.mkdir()
        elif kind == "file":
            victim.write_bytes(b"second")
        else:
            os.symlink("a.txt", victim)

    before_open(recorder, monkeypatch, b"victim", swap, checks_only=True)
    src = support.source(root)
    assert set(await _entries(src)) == {"a.txt"}  # not listed with the other entry's facts
    if victim.is_dir() and not victim.is_symlink():
        victim.rmdir()
    else:
        victim.unlink()
    os.rename(aside, victim)
    with pytest.raises(Vanished):
        await _stat(src, "victim")
    assert recorder.opened == set()


# --- an ``O_PATH`` open that fails (amendment item 3) --------------------------------------


@pytest.mark.parametrize("name", ["sub", "a.txt"])
@pytest.mark.parametrize("code", [errno.ENOENT, errno.ENOTDIR, errno.ELOOP])
async def test_an_entry_gone_at_its_open(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, name: str, code: int
) -> None:
    _tree(root)
    before_open(recorder, monkeypatch, name.encode(), failing(code), checks_only=True)
    src = support.source(root)
    assert set(await _entries(src)) == {"a.txt", "sub"} - {name}
    with pytest.raises(Vanished):
        await _stat(src, name)


async def test_a_listed_directory_that_cannot_be_opened(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    _tree(root)
    with monkeypatch.context() as patch:
        before_open(recorder, patch, b"sub", failing(errno.EACCES))
        assert (await _listed(support.source(root)))["sub"] == ("skipped", "unreadable_directory")
    with monkeypatch.context() as patch:
        before_open(recorder, patch, b"sub", failing(errno.EMFILE))
        with pytest.raises(ListingFailed):
            await support.discover(support.source(root), guard=False)
        with pytest.raises(ListingFailed):
            await support.changes(support.source(root), None, guard=False)


async def test_a_directory_only_its_mount_check_cannot_open(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, seam: MountSeam
) -> None:
    """The listing keeps the ``st_dev`` rule; the walk's own open still refuses the mount."""
    _tree(root)
    before_open(recorder, monkeypatch, b"sub", failing(errno.EMFILE), checks_only=True)
    src = support.source(root)
    assert f"sub/{CANARY}" in await _listed(src)  # on the root's mount nothing is lost
    seam.put(root / "sub", OTHER_MOUNT)
    assert await _listed(src) == {"a.txt": ("available", None)}
    assert [c.path for c in (await support.full_pass(support.source(root)))[0]] == ["a.txt"]


async def test_a_file_that_cannot_be_opened(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(root, "d/f.txt", b"f")
    src = support.source(root)
    with monkeypatch.context() as patch:
        before_open(recorder, patch, b"f.txt", failing(errno.EACCES), checks_only=True)
        assert not (await _entries(src, ("d",)))["f.txt"].same_volume
        assert not (await _stat(src, "d", "f.txt")).same_volume
    before_open(recorder, monkeypatch, b"f.txt", failing(errno.EMFILE), checks_only=True)
    await _all_refused(
        src,
        BackendFailure,
        [lambda b: b.list_directory(("d",)), lambda b: b.stat_path(("d", "f.txt"))],
    )
    with pytest.raises(ListingFailed):
        await support.discover(src, guard=False)


async def test_a_known_file_that_cannot_be_opened_fails_the_sweep(
    root: Path, clock: Clock, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``EMFILE`` in ``stat_path`` alone (the listing leaves the file out here)."""
    path = write(root, "f.txt", b"f")
    write(root, "g.txt", b"g")
    passes = Passes(support.source(root), clock)
    await passes.run()
    real = local_listing.list_entries

    def without(fd: int, volume: local_fs.Volume) -> tuple[Entry, ...]:
        with monkeypatch.context() as patch:
            patch.setattr(recorder, "open", OsRecorder.open.__get__(recorder))
            return tuple(e for e in real(fd, volume) if e.name != "f.txt")

    before_open(recorder, monkeypatch, b"f.txt", failing(errno.EMFILE), checks_only=True)
    monkeypatch.setattr(local_listing, "list_entries", without)
    with pytest.raises(ListingFailed):
        await passes.run(guard=False)
    assert not support.view_of(passes.src).items()[file_id(path)].deleted


@pytest.mark.parametrize(("code", "error"), [(errno.EACCES, Unreadable), (5, BackendFailure)])
async def test_a_directory_as_the_last_name_raises(
    root: Path,
    recorder: OsRecorder,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    error: type[BackendError],
) -> None:
    _tree(root)
    before_open(recorder, monkeypatch, b"sub", failing(code), checks_only=True)
    await _all_refused(support.source(root), error, [lambda b: b.stat_path(("sub",))])


@pytest.mark.parametrize("name", ["sub", "a.txt"])
async def test_a_failing_fstat_is_raised(
    root: Path, recorder: OsRecorder, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _tree(root)
    real = recorder.fstat

    def fstat(fd: int) -> os.stat_result:
        if recorder.path_fds.get(fd) == name.encode():
            raise OSError(errno.EIO, "input/output error")
        return real(fd)

    monkeypatch.setattr(recorder, "fstat", fstat)
    await _all_refused(
        support.source(root),
        BackendFailure,
        [lambda b: b.list_directory(()), lambda b: b.stat_path((name,))],
    )
    assert recorder.opened == set()


async def test_links_and_special_files_are_not_opened(root: Path, recorder: OsRecorder) -> None:
    os.symlink("nowhere", root / "link")
    os.mkfifo(root / "pipe")
    src = support.source(root)
    entries = await _entries(src)
    assert {(e.name, e.kind, e.same_volume) for e in entries.values()} == {
        ("link", "symlink", True),
        ("pipe", "special", True),
    }
    assert (await _stat(src, "pipe")).kind == "special"
    opened = {path for call, path in recorder.calls if call == "open"}
    assert not opened & {b"link", b"pipe"}


# --- real bind mounts ---------------------------------------------------------------------

REAL = """
import asyncio, json, os, subprocess, sys
from pathlib import Path
from tests.connectors.files import support
from brain.connectors.files.backend import BackendError, open_backend

async def main():
    share, outside = Path(sys.argv[1]), Path(sys.argv[2])
    canary = outside / sys.argv[3]
    for source, target in ((outside, share / "mnt"), (canary, share / "file")):
        subprocess.run(["mount", "--bind", str(source), str(target)], check=True)
    one_device = {os.stat(p).st_dev for p in (share, share / "mnt", share / "file")}
    src = support.source(share)
    found = support.ids(await support.discover(src))
    changed = (await support.full_pass(src))[0]
    refused = []
    for path in (("mnt", canary.name), ("file",)):
        for method, extra in (("read_file", (100,)), ("access", ())):
            async with open_backend(src) as backend:
                try:
                    await getattr(backend, method)(path, os.stat(canary).st_ino, *extra)
                except BackendError as error:
                    refused.append(type(error).__name__)
    print(json.dumps({
        "devices": len(one_device),
        "found": {k: v[1:] for k, v in found.items()},
        "changed": [c.path for c in changed],
        "refused": refused,
    }))

asyncio.run(main())
"""


def test_real_bind_mounts_of_the_same_filesystem(tmp_path: Path) -> None:
    base = tmp_path.resolve()
    share, outside = base / "share", base / "outside"
    write(share, "a.txt", b"a")
    write(share, "file", b"covered")
    (share / "mnt").mkdir()
    write(outside, CANARY, b"LEAK-CANARY")
    unshare = ["unshare", "-rm"]
    try:
        probe = subprocess.run(
            [*unshare, "mount", "--bind", str(outside), str(share / "mnt")],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except OSError:
        pytest.skip("no unshare here; the seam cases cover this")
    if probe.returncode != 0:
        pytest.skip("no user and mount namespace here (unshare -rm); the seam cases cover this")
    done = subprocess.run(
        [*unshare, sys.executable, "-c", REAL, str(share), str(outside), CANARY],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=REPOSITORY,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "devices": 1,  # only the mount id differs
        "found": {"a.txt": ["available", None], "file": list(OTHER), "mnt": list(OTHER)},
        "changed": ["a.txt"],
        "refused": ["Vanished"] * 4,
    }
