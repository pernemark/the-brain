"""Fixtures of the file-share connector tests: a share root, an outside tree and a fake clock."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain.connectors.files import (
    local_access,
    local_backend,
    local_fs,
    local_listing,
    local_proc,
    local_read,
    local_volume,
)
from brain.connectors.files.backend import ItemAccess
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.still_above import StillAbove, hold_still
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME, Clock


@pytest.fixture(autouse=True)
def still_above(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> StillAbove:
    """The directories above ``tmp_path`` stand still (``docs/work/M12-120.md`` decision 1)."""
    still = hold_still(monkeypatch)
    still.above(tmp_path)
    return still


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The configured root: an empty directory whose path holds no symbolic link."""
    path = tmp_path.resolve() / "share"
    path.mkdir()
    return path


def _searchable_by_all(path: Path) -> bool:
    return all(os.stat(p).st_mode & stat.S_IXOTH for p in (path, *path.parents))


def _restore(path: Path) -> None:
    for parent, directories, _ in os.walk(path):
        for name in directories:
            os.chmod(os.path.join(parent, name), 0o755)


@pytest.fixture
def open_root(still_above: StillAbove) -> Iterator[Path]:
    """A root every user may reach (each directory above it searchable by others, unlike pytest's
    own 0700 base), so a change to group, other or named ACL grants shows in the evidence
    (``docs/work/M04-8.md`` criterion 3). Synthetic files only; removed afterwards."""
    for candidate in (tempfile.gettempdir(), "/tmp", "/var/tmp"):
        base = Path(candidate).resolve()
        if base.is_dir() and _searchable_by_all(base):
            break
    else:
        pytest.fail("no temporary directory searchable by every user")
    made = Path(tempfile.mkdtemp(prefix="brain-files-", dir=base)).resolve()
    made.chmod(0o755)
    still_above.above(made)  # ``/tmp``, also where pytest's own base is elsewhere
    path = made / "share"
    path.mkdir(0o755)
    path.chmod(0o755)
    try:
        yield path
    finally:
        made.chmod(0o755)
        _restore(made)
        shutil.rmtree(made)


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A directory beside the root holding a canary file that must never be read."""
    path = tmp_path.resolve() / "outside"
    path.mkdir()
    (path / OUTSIDE_NAME).write_bytes(OUTSIDE_CANARY)
    return path


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()

    async def now_ns(backend: object) -> int:
        return await fake.now_ns(backend)

    monkeypatch.setattr(local_backend.LocalBackend, "now_ns", now_ns)
    return fake


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, root: Path) -> OsRecorder:
    """Every ``os`` call of the local backend, checked as it is made (M04-6 and M04-7 criterion
    4); the ``/proc`` allow-list is open only inside ``local_access.access``, and only for
    ``fdinfo`` inside ``local_volume.same_mount`` (M04-10 decision 3)."""
    recording = OsRecorder(os, str(root))
    for module in (local_fs, local_listing, local_read, local_access, local_proc, local_volume):
        monkeypatch.setattr(module, "os", recording)
    original = local_access.access
    original_root = local_access.root_access

    def access(root: local_fs.Root, names: tuple[str, ...], file_id: int) -> ItemAccess:
        recording.begin_access()
        try:
            return original(root, names, file_id)
        finally:
            recording.end_access()

    def root_access(root: local_fs.Root) -> ItemAccess:
        recording.begin_access()
        try:
            return original_root(root)
        finally:
            recording.end_access()

    original_mount = local_volume.same_mount

    def same_mount(root: local_fs.Root, covering_depth: int) -> bool:
        recording.begin_mount_check()
        try:
            return original_mount(root, covering_depth)
        finally:
            recording.end_mount_check()

    monkeypatch.setattr(local_volume, "same_mount", same_mount)
    monkeypatch.setattr(local_access, "access", access)
    monkeypatch.setattr(local_access, "root_access", root_access)
    return recording
