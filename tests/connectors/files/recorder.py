"""A recorder of the local backend's file system calls (``docs/work/M04-6.md`` criterion 4).

It stands in for the ``os`` module of ``local_fs`` and ``local_read`` and checks every call as it is
made. Allowed: ``open`` of ``/`` (``O_DIRECTORY | O_NOFOLLOW``), the first step of opening the root
one component at a time; ``dup`` of a descriptor; ``open`` of one raw component relative to a
directory descriptor with ``O_NOFOLLOW`` and either ``O_DIRECTORY`` or ``O_PATH``; ``open`` of
``/proc/self/fd/<n>`` for an ``O_PATH`` descriptor the backend opened and ``fstat``-checked;
``stat`` of one component relative to a descriptor without following links; ``scandir`` of a
descriptor; ``read`` of a descriptor opened through ``/proc/self/fd``. Anything else (``lstat``,
``readlink``, ``listdir`` or ``scandir`` of a path, a joined or absolute path) is a violation.
"""

from __future__ import annotations

import os
import threading
from types import ModuleType
from typing import Any

PROC = "/proc/self/fd/"


def _one_component(name: object) -> bool:
    return (
        type(name) is bytes
        and name not in (b"", b".", b"..")
        and b"/" not in name
        and b"\x00" not in name
    )


class OsRecorder:
    def __init__(self, real: ModuleType, root: str) -> None:
        self._real = real
        self.root = root
        self.lock = threading.Lock()
        self.violations: list[str] = []
        self.calls: list[tuple[str, object]] = []
        self.path_fds: dict[int, bytes] = {}  # O_PATH descriptor -> the name it opened
        self.checked: set[int] = set()
        self.read_fds: dict[int, bytes] = {}  # reading descriptor -> the name behind it
        self.reopened: list[bytes] = []  # every name opened for reading
        self.reads: list[bytes] = []  # the name behind every read call

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def _bad(self, what: str) -> None:
        with self.lock:
            self.violations.append(what)

    def open(self, path: Any, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        self.calls.append(("open", path))
        o_path = getattr(self._real, "O_PATH", 0)
        nofollow = bool(flags & os.O_NOFOLLOW)
        reading: bytes | None = None
        if dir_fd is None and path == "/":
            if not (nofollow and flags & os.O_DIRECTORY):
                self._bad("/ opened without O_NOFOLLOW | O_DIRECTORY")
        elif type(dir_fd) is int and _one_component(path):
            if not nofollow or not (flags & os.O_DIRECTORY or flags & o_path):
                self._bad("a component opened without O_NOFOLLOW and O_DIRECTORY or O_PATH")
        elif dir_fd is None and type(path) is str and path.startswith(PROC):
            number = int(path[len(PROC) :])
            if number not in self.path_fds or number not in self.checked or flags & o_path:
                self._bad("a /proc/self/fd reopen of a descriptor the backend did not check")
            reading = self.path_fds.get(number, b"?")
        else:
            self._bad("an open of a joined, absolute or relative path")
        fd: int = self._real.open(path, flags, mode, dir_fd=dir_fd)
        with self.lock:
            if flags & o_path and type(path) is bytes:
                self.path_fds[fd] = path
            if reading is not None:
                self.read_fds[fd] = reading
                self.reopened.append(reading)
        return fd

    def fstat(self, fd: int) -> os.stat_result:
        with self.lock:
            if fd in self.path_fds:
                self.checked.add(fd)
        status: os.stat_result = self._real.fstat(fd)
        return status

    def stat(self, path: Any, *, dir_fd: int | None = None, follow_symlinks: bool = True) -> Any:
        self.calls.append(("stat", path))
        if type(dir_fd) is not int or not _one_component(path) or follow_symlinks:
            self._bad("a stat that is not one component in a descriptor, unfollowed")
        return self._real.stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def scandir(self, path: Any) -> Any:
        self.calls.append(("scandir", path))
        if type(path) is not int:
            self._bad("a scandir of a path")
        return self._real.scandir(path)

    def read(self, fd: int, size: int) -> bytes:
        with self.lock:
            name = self.read_fds.get(fd)
            self.reads.append(name or b"?")
        if name is None:
            self._bad("a read of a descriptor not reopened through /proc/self/fd")
        data: bytes = self._real.read(fd, size)
        return data

    def close(self, fd: int) -> None:
        with self.lock:
            self.path_fds.pop(fd, None)
            self.checked.discard(fd)
            self.read_fds.pop(fd, None)
        self._real.close(fd)

    def lstat(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("lstat")
        return self._real.lstat(*args, **kwargs)

    def readlink(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("readlink")
        return self._real.readlink(*args, **kwargs)

    def listdir(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("listdir")
        return self._real.listdir(*args, **kwargs)

    def walk(self, *args: Any, **kwargs: Any) -> Any:
        self._bad("walk")
        return self._real.walk(*args, **kwargs)
