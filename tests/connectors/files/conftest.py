"""Fixtures of the file-share connector tests: a share root, an outside tree and a fake clock."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME, Clock

from brain.connectors.files import local_access, local_backend, local_fs, local_proc, local_read
from brain.connectors.files.backend import ItemAccess


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """The configured root: an empty directory whose path holds no symbolic link."""
    path = tmp_path.resolve() / "share"
    path.mkdir()
    return path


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
    4); the ``/proc`` allow-list is open only inside ``local_access.access``."""
    recording = OsRecorder(os, str(root))
    for module in (local_fs, local_read, local_access, local_proc):
        monkeypatch.setattr(module, "os", recording)
    original = local_access.access

    def access(root: local_fs.Root, names: tuple[str, ...], file_id: int) -> ItemAccess:
        recording.begin_access()
        try:
            return original(root, names, file_id)
        finally:
            recording.end_access()

    monkeypatch.setattr(local_access, "access", access)
    return recording
