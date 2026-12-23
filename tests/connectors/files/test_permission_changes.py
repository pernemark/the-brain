"""Permission changes reach the key, the reported change and ``permissions`` (``docs/work/M04-8.md``
criterion 3, decision 4).

The root is ``open_root`` (every directory above it searchable by others), so group, other and
named ACL grants show in the evidence. Every id is synthetic, every host under ``.test``.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from brain.connectors.files import FileShareConnector, local_proc
from brain.core.connector_api import Change, ItemRef, PermissionUnknown
from tests.connectors.files import support
from tests.connectors.files.acl_support import acl, acl_supported, set_acl
from tests.connectors.files.support import Clock, Passes, file_id, is_root, umask_zero, write

pytestmark = pytest.mark.anyio
HOST = "share.test"
DEFAULT_ATTRIBUTE = "system.posix_acl_default"
SYNTHETIC_MOUNT = 999_998


def _passes(root: Path, clock: Clock) -> Passes:
    return Passes(support.source_with(root, {"principal_host": HOST}), clock)


async def _evidence(passes: Passes, root: Path, rel: str) -> frozenset[str]:
    ref = ItemRef(file_id(root / rel), rel)
    evidence = await FileShareConnector().permissions(passes.src, ref)
    by_id = await FileShareConnector().permissions(passes.src, ItemRef(ref.external_id))
    assert by_id.principals == evidence.principals  # by id through the view (criterion 5)
    return frozenset(evidence.principal_strings())


def _uid(n: int) -> str:
    return f"fs:uid/{HOST}/{n}"


def _gid(n: int) -> str:
    return f"fs:gid/{HOST}/{n}"


OTHER = f"fs:other/{HOST}"


def can_search_a_closed_directory() -> bool:
    """Whether this process lists a mode-000 directory (root with ``CAP_DAC_READ_SEARCH``)."""
    with tempfile.TemporaryDirectory() as directory:
        probe = Path(directory) / "closed"
        probe.mkdir(0)
        try:
            os.listdir(probe)
        except PermissionError:
            return False
        finally:
            probe.chmod(0o700)
        return True


def _other_group(gid: int) -> int | None:
    if is_root():
        return 5003
    others = [g for g in os.getgroups() if g != gid]
    return others[0] if others else None


async def test_changes_on_a_file(open_root: Path, clock: Clock) -> None:
    root = open_root
    if not acl_supported(root):
        pytest.fail("the test filesystem stores no POSIX ACLs (criterion 3 needs them)")
    with umask_zero():
        path = write(root, "f.txt")
        path.chmod(0o644)
        write(root, "g.txt").chmod(0o644)
    status = os.stat(path)
    uid, gid = status.st_uid, status.st_gid
    passes = _passes(root, clock)
    (first,) = [c for c in await passes.run() if c.path == "f.txt"]
    before = await _evidence(passes, root, "f.txt")
    assert before == support.open_evidence(HOST, path)
    assert {_uid(uid), _gid(gid), OTHER} <= before

    steps: list[tuple[str, Callable[[], None], Callable[[frozenset[str]], bool]]] = [
        ("chmod o-r", lambda: path.chmod(0o640), lambda e: OTHER not in e),
        (
            "add a named user",
            lambda: set_acl(path, acl(6, 4, 4, mask=4, users=[(5004, 4)])),
            lambda e: _uid(5004) in e and OTHER in e,
        ),
        ("remove it", lambda: set_acl(path, acl(6, 4, 4)), lambda e: _uid(5004) not in e),
        (
            "add a named group",
            lambda: set_acl(path, acl(6, 4, 0, mask=4, groups=[(5005, 4)])),
            lambda e: _gid(5005) in e,
        ),
        (
            "change the mask",
            lambda: set_acl(path, acl(6, 4, 0, mask=0, groups=[(5005, 4)])),
            lambda e: _gid(5005) not in e and _gid(gid) not in e,
        ),
    ]
    other_group = _other_group(gid)
    if other_group is not None:
        steps.insert(
            1, ("chgrp", lambda: os.chown(path, -1, other_group), lambda e: _gid(other_group) in e)
        )
    if is_root():
        steps.insert(1, ("chown", lambda: os.chown(path, 5002, -1), lambda e: _uid(5002) in e))
    previous: Change = first
    for name, action, holds in steps:
        action()
        found = await passes.run()
        assert [(c.kind, c.path) for c in found] == [("changed", "f.txt")], name
        (again,) = found
        assert again.source_revision == previous.source_revision, name
        assert again.change_key != previous.change_key, name
        evidence = await _evidence(passes, root, "f.txt")
        assert evidence != before, name
        assert holds(evidence), (name, evidence)
        previous, before = again, evidence
    assert len(steps) >= 6 or not is_root()


def _directory_tree(root: Path) -> None:
    with umask_zero():
        for name, mode in (
            ("d/open.txt", 0o644),
            ("d/private.txt", 0o600),
            ("d/s/deep.txt", 0o644),
        ):
            write(root, name).chmod(mode)
        write(root, "other.txt").chmod(0o644)
        for directory in ("d", "d/s"):
            (root / directory).chmod(0o755)


async def test_other_execute_removed_from_a_directory(open_root: Path, clock: Clock) -> None:
    """Exactly the files below whose evidence changed: not the 0600 file, not the file beside."""
    root = open_root
    _directory_tree(root)
    passes = _passes(root, clock)
    await passes.run()
    before = {rel: await _evidence(passes, root, rel) for rel in ("d/open.txt", "d/s/deep.txt")}
    (root / "d").chmod(0o754)
    found = await passes.run()
    assert sorted((c.kind, c.path) for c in found) == [
        ("changed", "d/open.txt"),
        ("changed", "d/s/deep.txt"),
    ]
    for rel, earlier in before.items():
        now = await _evidence(passes, root, rel)
        assert earlier == support.open_evidence(HOST, root / rel)
        closed = os.stat(root / "d")  # only its owner and group may still search it
        assert now == {_uid(closed.st_uid), _gid(closed.st_gid)}
    (root / "d").chmod(0o755)
    found = await passes.run()
    assert sorted(str(c.path) for c in found) == ["d/open.txt", "d/s/deep.txt"]


async def test_a_directory_closed_with_mode_000(open_root: Path, clock: Clock) -> None:
    root = open_root
    _directory_tree(root)
    passes = _passes(root, clock)
    ids = {c.path: c.external_id for c in await passes.run()}
    below = ["d/open.txt", "d/private.txt", "d/s/deep.txt"]
    (root / "d").chmod(0o000)
    try:
        found = await passes.run()
        if can_search_a_closed_directory():
            # Root lists it; nobody may search it, so every file below has empty evidence.
            assert sorted((c.kind, c.path) for c in found) == [("changed", p) for p in below]
            for rel in below:
                assert await _evidence(passes, root, rel) == frozenset()
        else:
            # The connector cannot list it: the files below leave the index (fail closed).
            assert sorted((c.kind, c.external_id) for c in found) == sorted(
                ("deleted", ids[p]) for p in below
            )
    finally:
        (root / "d").chmod(0o755)
    assert sorted(str(c.path) for c in await passes.run()) == below


async def test_a_default_acl_change_changes_no_file(open_root: Path, clock: Clock) -> None:
    root = open_root
    if not acl_supported(root):
        pytest.fail("the test filesystem stores no POSIX ACLs (criterion 3 needs them)")
    _directory_tree(root)
    passes = _passes(root, clock)
    await passes.run()
    default = acl(7, 5, 5, mask=5, groups=[(5006, 5)])
    os.setxattr(root / "d", DEFAULT_ATTRIBUTE, default, follow_symlinks=False)
    assert await passes.run() == []


async def test_unknown_evidence_is_reported_and_refused(
    open_root: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A seam puts every regular file on a synthetic ``cifs`` mount (the root's own mount is
    unchanged, so the root guard passes): the file's evidence becomes unknown."""
    root = open_root
    write(root, "f.txt").chmod(0o644)
    passes = _passes(root, clock)
    await passes.run()
    real_mount_id, real_mountinfo = local_proc.mount_id, local_proc.mountinfo

    def mount_id(fd: int) -> int | None:
        return SYNTHETIC_MOUNT if stat.S_ISREG(os.fstat(fd).st_mode) else real_mount_id(fd)

    def mountinfo() -> str | None:
        text = real_mountinfo()
        line = f"{SYNTHETIC_MOUNT} 1 0:99 / /synthetic rw,relatime - cifs synthetic rw\n"
        return None if text is None else text + line

    monkeypatch.setattr(local_proc, "mount_id", mount_id)
    monkeypatch.setattr(local_proc, "mountinfo", mountinfo)
    found = await passes.run(guard=False)
    assert [(c.kind, c.path) for c in found] == [("changed", "f.txt")]
    with pytest.raises(PermissionUnknown):
        await FileShareConnector().permissions(passes.src, ItemRef(file_id(root / "f.txt")))
    assert await passes.run(guard=False) == []


async def test_an_mtime_change_is_no_permission_change(open_root: Path, clock: Clock) -> None:
    root = open_root
    path = write(root, "f.txt")
    path.chmod(0o644)
    passes = _passes(root, clock)
    (first,) = await passes.run()
    before = await _evidence(passes, root, "f.txt")
    os.utime(path, ns=(10**18, 10**18))
    found = await passes.run()
    # ctime moved, so the file is reported, with the same revision and the same evidence.
    assert [(c.kind, c.source_revision) for c in found] == [("changed", first.source_revision)]
    assert await _evidence(passes, root, "f.txt") == before
