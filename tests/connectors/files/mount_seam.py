"""A seam over ``local_proc.mount_id`` (``docs/work/M04-21.md``): the mount id a bind mount of the
same filesystem would give, or ``None`` (unreadable), for chosen inodes; ``st_dev`` stays real."""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from brain.connectors.files import local_proc
from tests.connectors.files.recorder import OsRecorder

OTHER_MOUNT = 999_995
OTHER_IDS = [OTHER_MOUNT, None]
OTHER_NAMES = ["another", "unreadable"]


class MountSeam:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ids: dict[int, int | None] = {}
        real = local_proc.mount_id

        def mount_id(fd: int) -> int | None:
            inode = os.fstat(fd).st_ino
            return self.ids[inode] if inode in self.ids else real(fd)

        monkeypatch.setattr(local_proc, "mount_id", mount_id)

    def put(self, path: Path, mount_id: int | None) -> None:
        self.ids[os.lstat(path).st_ino] = mount_id


def before_open(
    recorder: OsRecorder,
    monkeypatch: pytest.MonkeyPatch,
    name: bytes,
    action: Callable[[], None],
    checks_only: bool = False,
) -> None:
    """``action`` before every open of the component ``name``; with ``checks_only`` only before the
    ``O_PATH`` ones (the look at an entry's mount). It may raise the ``OSError`` of the open."""
    real = recorder.open

    def opener(path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        if path == name and (flags & os.O_PATH or not checks_only):
            action()
        return real(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(recorder, "open", opener)


def failing(code: int) -> Callable[[], None]:
    def fail() -> None:
        raise OSError(code, errno.errorcode[code])

    return fail
