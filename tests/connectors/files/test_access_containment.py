"""Containment of ``access`` (``docs/work/M04-7.md`` criterion 4).

Every call over a full ``access`` is checked by the recorder (``recorder.py``): the root's
component-wise open, one component relative to a ``dir_fd``, attribute calls on
``/proc/self/fd/<n>`` of a checked descriptor, and the allowed ``/proc`` reads. The M04-6 symlink
escape fixtures each put an ACL granting a canary id on the outside canary; that id never reaches a
result. Races are driven by wrapping the step just before the next one. Every tree is synthetic and
every host is under ``.test``.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import FileShareConnector, local_access, local_proc
from brain.connectors.files.backend import BackendError, ItemAccess, open_backend
from brain.core.connector_api import (
    ConnectorError,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Source,
)
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.backend_conformance import posix
from tests.connectors.files.recorder import FDINFO, PROC_FILES, OsRecorder
from tests.connectors.files.support import OUTSIDE_NAME, file_id, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
CANARY_UID = 4271  # synthetic: granted only by the outside canary's ACL
CANARY_GID = 4272
CANARY = (f"fs:uid/{HOST}/{CANARY_UID}", f"fs:gid/{HOST}/{CANARY_GID}")


@pytest.fixture(autouse=True)
def _acls(tmp_path: Path) -> None:
    if not acl_supported(tmp_path):
        pytest.skip("the test directory's filesystem stores no POSIX ACL")


def _src(root: Path) -> Source:
    return support.source(root, principal_host=HOST)


def _grant_canary(path: Path) -> None:
    """An ACL on ``path`` (outside the root) naming the canary ids, the only place they appear."""
    set_acl(path, acl(7, 5, 5, mask=7, users=[(CANARY_UID, 7)], groups=[(CANARY_GID, 7)]))


def _outside_canary(outside: Path) -> None:
    _grant_canary(outside)
    _grant_canary(outside / OUTSIDE_NAME)


def _no_canary(value: object) -> None:
    text = repr(value)
    for principal in CANARY:
        assert principal not in text
    assert str(CANARY_UID) not in text
    assert OUTSIDE_NAME not in text


async def _permissions(src: Source, ref: ItemRef) -> PermissionEvidence | PermissionUnknown:
    caught: PermissionUnknown | None = None
    try:
        return await FileShareConnector().permissions(src, ref)
    except PermissionUnknown as unknown:
        caught = unknown
    assert caught is not None
    assert caught.__cause__ is None
    assert caught.__context__ is None
    return caught


async def _unknown(src: Source, ref: ItemRef) -> None:
    result = await _permissions(src, ref)
    assert isinstance(result, PermissionUnknown)
    _no_canary((result, result.args))


async def _access(src: Source, ref: ItemRef) -> ItemAccess:
    names = tuple(str(ref.path).split("/"))
    async with open_backend(src) as backend:
        return posix(await backend.access(names, int(ref.external_id[4:])))


async def _refused(src: Source, ref: ItemRef) -> None:
    """Both the backend's ``access`` and ``permissions`` refuse ``ref``."""
    with pytest.raises((BackendError, ConnectorError)) as raised:
        await _access(src, ref)
    _no_canary((raised.value, raised.value.args))
    await _unknown(src, ref)


def _tree(root: Path) -> ItemRef:
    root.chmod(0o755)
    file = write(root, "a/b/c.txt", b"synthetic")
    set_acl(file, acl(6, 4, 0, mask=4, groups=[(5001, 4)]))
    return ItemRef(file_id(file), "a/b/c.txt")


# --- the recorder over a full call --------------------------------------------------------


async def test_a_full_access_is_contained(root: Path, recorder: OsRecorder) -> None:
    ref = _tree(root)
    found = await _access(_src(root), ref)
    assert recorder.violations == []
    proc = [path for kind, path, _ in recorder.events if kind == "proc"]
    fixed = sorted(path for path in proc if not path.startswith(FDINFO))
    assert fixed == sorted(PROC_FILES)  # each fixed file exactly once
    fdinfo = [int(path[len(FDINFO) :]) for path in proc if path.startswith(FDINFO)]
    listed = [fd for call, fd in recorder.attributes if call == "listxattr"]
    assert len(fdinfo) == len(found.nodes)
    assert fdinfo == list(dict.fromkeys(listed))  # each node's own descriptor, in node order
    # A directory another process writes in is read again (``docs/work/M04-23.md`` decision 1).
    assert all(1 <= listed.count(fd) <= local_access.MAX_READS for fd in fdinfo)
    assert listed.count(fdinfo[-1]) == 1  # the file
    assert len(set(fdinfo)) == len(fdinfo)
    # ``/``, every directory above the root, the root, a, b and the file
    assert len(found.nodes) == len(root.parts) + 2 + 1
    assert [n.kind for n in found.nodes][-1] == "file"
    assert ("open", "/") in recorder.calls
    assert ("open", str(root)) not in recorder.calls
    assert recorder.reads == []  # the file is never opened for reading
    assert recorder.opened == set()  # every descriptor of the call is closed


async def test_mountinfo_read_last_with_nodes_open(root: Path, recorder: OsRecorder) -> None:
    ref = _tree(root)
    await _access(_src(root), ref)
    assert recorder.violations == []
    proc = [(path, held) for kind, path, held in recorder.events if kind == "proc"]
    assert proc[-1][0] == "/proc/self/mountinfo"
    node_fds = {int(path[len(FDINFO) :]) for path, _ in proc if path.startswith(FDINFO)}
    assert node_fds
    assert node_fds <= proc[-1][1]  # every node's descriptor is open while mountinfo is read
    last_fdinfo = max(i for i, (path, _) in enumerate(proc) if path.startswith(FDINFO))
    first_fixed = min(i for i, (path, _) in enumerate(proc) if not path.startswith(FDINFO))
    assert last_fdinfo < first_fixed


async def test_the_mountinfo_read_after_the_fdinfo_reads_is_used(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    ref = _tree(root)
    real = local_proc.mountinfo()
    assert real is not None
    state = {"text": "early\n"}
    original = local_proc.mount_id

    def mount_id(fd: int) -> int | None:
        found = original(fd)
        state["text"] = real  # the content only after the descriptors' fdinfo
        return found

    def mountinfo() -> str | None:
        text = state["text"]
        state["text"] = "late\n"  # a second read would see this
        return text

    monkeypatch.setattr(local_proc, "mount_id", mount_id)
    monkeypatch.setattr(local_proc, "mountinfo", mountinfo)
    found = await _access(_src(root), ref)
    assert found.mountinfo == real
    assert isinstance(await _permissions(_src(root), ref), PermissionEvidence)


# --- symlink escapes ----------------------------------------------------------------------


def _loop(root: Path, _outside: Path) -> None:
    os.symlink(root / "g", root / "f")
    os.symlink(root / "f", root / "g")


def _inside(root: Path, _outside: Path) -> None:
    write(root, "inside.txt")
    os.symlink("inside.txt", root / "f")


ESCAPES: dict[str, Callable[[Path, Path], None]] = {
    "file to outside": lambda r, o: os.symlink(o / OUTSIDE_NAME, r / "f"),
    "directory to outside": lambda r, o: os.symlink(o, r / "f"),
    "relative": lambda r, o: os.symlink(f"../outside/{OUTSIDE_NAME}", r / "f"),
    "dangling": lambda r, o: os.symlink(r / "nowhere", r / "f"),
    "loop": _loop,
    "to a file inside": _inside,
}


@pytest.mark.parametrize("make", ESCAPES.values(), ids=ESCAPES.keys())
async def test_a_symlink_never_contributes(
    root: Path, outside: Path, recorder: OsRecorder, make: Callable[[Path, Path], None]
) -> None:
    _outside_canary(outside)
    make(root, outside)
    src = _src(root)
    await _refused(src, ItemRef(file_id(root / "f"), "f"))
    await _refused(src, ItemRef(file_id(outside / OUTSIDE_NAME), "f"))
    await _refused(src, ItemRef(file_id(outside / OUTSIDE_NAME), f"f/{OUTSIDE_NAME}"))
    for item in (await support.discover(src, guard=False)).items:
        _no_canary(await _permissions(src, item.ref))
    assert recorder.violations == []


async def test_a_symlink_in_the_middle_of_a_path(
    root: Path, outside: Path, recorder: OsRecorder
) -> None:
    _outside_canary(outside)
    os.symlink(outside, root / "a")
    src = _src(root)
    await _refused(src, ItemRef(file_id(outside / OUTSIDE_NAME), f"a/{OUTSIDE_NAME}"))
    await _refused(src, ItemRef(file_id(outside), "a"))
    assert recorder.violations == []
    assert recorder.reads == []


# --- races --------------------------------------------------------------------------------


def _before(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    step: Callable[..., None],
    when: Callable[..., bool] = lambda *_: True,
) -> list[int]:
    """Run ``step`` once, just before the first call of ``local_access.<name>`` that ``when``
    accepts; the list returned counts the steps run."""
    original = getattr(local_access, name)
    ran: list[int] = []

    def wrapped(*args: Any) -> Any:
        if not ran and when(*args):
            ran.append(1)
            step(*args)
        return original(*args)

    monkeypatch.setattr(local_access, name, wrapped)
    return ran


async def test_a_directory_replaced_by_a_symlink_between_components(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outside_canary(outside)
    file = write(root, f"a/b/{OUTSIDE_NAME}", b"inside")
    ref = ItemRef(file_id(file), f"a/b/{OUTSIDE_NAME}")

    def swap(*_: object) -> None:
        os.rename(root / "a" / "b", root / "old-b")
        os.symlink(outside, root / "a" / "b")

    ran = _before(monkeypatch, "open_dir", swap, lambda _scope, _fd, name, _dev: name == "b")
    await _unknown(_src(root), ref)
    assert ran == [1]
    await _refused(_src(root), ItemRef(file_id(outside / OUTSIDE_NAME), ref.path))


async def test_a_file_swapped_after_its_open(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _outside_canary(outside)
    file = write(root, "a/f.txt", b"inside")
    ref = ItemRef(file_id(file), "a/f.txt")

    def swap(*_: object) -> None:
        os.rename(file, root / "a" / "old.txt")
        os.link(outside / OUTSIDE_NAME, file)  # the outside canary, with its ACL, under the name

    ran = _before(monkeypatch, "read_node", swap, lambda _fd, kind: kind == "file")
    with pytest.raises(BackendError):
        await _access(_src(root), ref)
    assert ran == [1]
    os.unlink(file)
    os.rename(root / "a" / "old.txt", file)
    ran.clear()
    await _unknown(_src(root), ref)
    assert ran == [1]


async def test_an_acl_changed_between_the_two_fstats(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    file = write(root, "f.txt", b"inside")
    set_acl(file, acl(6, 4, 0, mask=4, groups=[(5001, 4)]))
    ref = ItemRef(file_id(file), "f.txt")
    original = local_access.get_attribute
    changed: list[int] = []

    def get_attribute(link: str) -> bytes | None:
        value = original(link)
        if not changed and os.stat(link).st_ino == os.stat(file).st_ino:
            changed.append(1)
            time.sleep(0.02)  # past the coarse clock tick, so the ctime moves
            set_acl(file, acl(6, 4, 0, mask=4, groups=[(5002, 4)]))  # the same mode: ctime only
        return value

    monkeypatch.setattr(local_access, "get_attribute", get_attribute)
    await _unknown(_src(root), ref)
    assert changed == [1]
    evidence = await _permissions(_src(root), ref)  # read again, the new ACL is consistent
    assert isinstance(evidence, PermissionEvidence)


async def test_a_directory_moved_out_of_the_root_after_the_reads(
    root: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = write(root, "a/f.txt", b"inside")
    ref = ItemRef(file_id(file), "a/f.txt")
    ran = _before(monkeypatch, "recheck", lambda *_: os.rename(root / "a", outside / "a"))
    await _unknown(_src(root), ref)
    assert ran == [1]


async def test_an_ancestor_exchanged_after_the_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    support.needs_known_evidence()
    parent = tmp_path / "parent"
    root = parent / "share"
    file = write(root, "f.txt", b"inside")
    ref = ItemRef(file_id(file), "f.txt")

    def exchange(*_: object) -> None:
        os.rename(parent, tmp_path / "old-parent")
        (parent / "share").mkdir(parents=True)
        os.rename(tmp_path / "old-parent" / "share" / "f.txt", parent / "share" / "f.txt")

    ran = _before(monkeypatch, "recheck_chain", exchange)
    await _unknown(_src(root), ref)
    assert ran == [1]
    assert isinstance(await _permissions(_src(root), ref), PermissionEvidence)
