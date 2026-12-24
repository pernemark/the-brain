"""The backend conformance suite run against the local directory backend (``docs/work/M04-6.md``
and ``docs/work/M04-7.md`` criterion 3)."""

from __future__ import annotations

import os
from contextlib import AbstractAsyncContextManager
from pathlib import Path

import pytest

from brain.connectors.files import local_access
from brain.connectors.files.backend import ShareBackend, open_backend
from tests.connectors.files.acl_support import acl, set_acl
from tests.connectors.files.backend_conformance import (
    AccessConformance,
    Facts,
    PosixShare,
    ShareUnderTest,
    facts_of,
)
from tests.connectors.files.recorder import OsRecorder
from tests.connectors.files.support import (
    OUTSIDE_CANARY,
    OUTSIDE_NAME,
    is_root,
    open_fds,
    source,
)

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

    def set_acl(self, path: str, value: bytes) -> None:
        set_acl(self._at(path), value)

    def chown(self, path: str, uid: int, gid: int) -> None:
        os.chown(self._at(path), uid, gid)


def _facts(path: Path, kind: str = "directory") -> Facts:
    status = os.stat(path, follow_symlinks=False)
    return (kind, status.st_uid, status.st_gid, status.st_mode & 0o777, status.st_ctime_ns)


def _oversize(monkeypatch: pytest.MonkeyPatch) -> None:
    """ext4 caps an attribute value below 65537 bytes: the read step is made to return more."""
    monkeypatch.setattr(local_access, "get_attribute", lambda link: b"\x02" + b"\x00" * 65536)


class TestLocalBackend(AccessConformance):
    @pytest.fixture
    def share(self, root: Path, outside: Path, recorder: OsRecorder) -> ShareUnderTest:
        src = source(root)

        def chain() -> tuple[Facts, ...]:
            return (*(_facts(p) for p in reversed(root.parents)), _facts(root))

        def opened() -> AbstractAsyncContextManager[ShareBackend]:
            return open_backend(src)

        return PosixShare(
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
            node_key=facts_of,
            root_chain=chain,
            above_key=lambda key: key[:-1],  # all but the change time
            operations=lambda: len(recorder.calls),
            can_chown=is_root(),
            facts=lambda rel: _facts(root / rel, "file" if (root / rel).is_file() else "directory"),
            above=lambda: tuple(_facts(p) for p in reversed(root.parents)),
            oversize=_oversize,
            acl=lambda group: acl(6, 4, 0, mask=4, groups=[(group, 4)]),
        )
