"""Fixtures of the file-share connector tests: a share root, an outside tree and a fake clock."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import OUTSIDE_CANARY, OUTSIDE_NAME, Clock

from brain.connectors.files import local_backend, local_fs, local_read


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
    """Every ``os`` call of the local backend, checked as it is made (criterion 4)."""
    recording = OsRecorder(os, str(root))
    monkeypatch.setattr(local_fs, "os", recording)
    monkeypatch.setattr(local_read, "os", recording)
    return recording
