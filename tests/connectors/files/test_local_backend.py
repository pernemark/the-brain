"""The backend conformance suite run against the local directory backend (criterion 3)."""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import pytest
from tests.connectors.files.backend_conformance import BackendConformance, ShareUnderTest
from tests.connectors.files.support import (
    OUTSIDE_CANARY,
    OUTSIDE_NAME,
    is_root,
    open_fds,
    source,
)

from brain.connectors.files.backend import ShareBackend, open_backend

pytestmark = pytest.mark.anyio


class LocalWriter:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _at(self, path: str) -> Path:
        return self.root / path

    def file(self, path: str, data: bytes) -> None:
        self._at(path).write_bytes(data)

    def directory(self, path: str) -> None:
        self._at(path).mkdir()

    def symlink(self, path: str, target: str) -> None:
        os.symlink(target, self._at(path))

    def fifo(self, path: str) -> None:
        os.mkfifo(self._at(path))

    def hard_link(self, path: str, existing: str) -> None:
        os.link(self._at(existing), self._at(path))

    def rename(self, old: str, new: str) -> None:
        os.rename(self._at(old), self._at(new))

    def chmod(self, path: str, mode: int) -> None:
        os.chmod(self._at(path), mode)


class TestLocalBackend(BackendConformance):
    @pytest.fixture
    def share(self, root: Path, outside: Path) -> ShareUnderTest:
        src = source(root)

        def opened() -> AbstractAsyncContextManager[ShareBackend]:
            return open_backend(src)

        return ShareUnderTest(
            writer=LocalWriter(root),
            open=opened,
            handles=open_fds,
            outside_dir=str(outside),
            outside_file=str(outside / OUTSIDE_NAME),
            canary=OUTSIDE_CANARY,
            escape_dir=f"../{outside.name}",
            escape_file=f"../{outside.name}/{OUTSIDE_NAME}",
            escape_file_id=os.lstat(outside / OUTSIDE_NAME).st_ino,
            can_deny=not is_root(),
        )
