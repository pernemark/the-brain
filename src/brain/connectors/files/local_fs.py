"""Contained directory access for the local backend (blocking; ``docs/work/M04-6.md`` criterion 4).

Every access is relative to a directory file descriptor and names exactly one component, checked
before any system call (:func:`component`). The root is opened once per contract call, one
component at a time from ``/`` (:func:`open_root`), so a symbolic link anywhere on its path, also
one swapped in above the root while the call runs, is never followed; every step of the call then
works on a duplicate of that descriptor whose ``(st_dev, st_ino)`` must be the root's
(:func:`enter_root`). Each further directory is opened with ``O_RDONLY | O_DIRECTORY | O_NOFOLLOW |
O_CLOEXEC`` from its parent's descriptor and ``fstat``-checked to be a directory on the root's
volume. No path
string is joined, normalised or resolved here. Every ``OSError`` becomes a backend error raised
outside the ``except`` block (:func:`syscall`), and every descriptor a call opens is closed before
it returns (:class:`Descriptors`, in ``finally``).
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass

from brain.connectors.files import backend as seam
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    Kind,
    TooLarge,
    Unreadable,
    Vanished,
)

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_NAME_BYTES = 255
_DENIED = (errno.EACCES, errno.EPERM)
_GONE = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP)


def classify(code: int | None) -> type[BackendError]:
    if code in _DENIED:
        return Unreadable
    if code in _GONE:
        return Vanished
    return BackendFailure


def syscall[R](call: Callable[..., R], *args: object, **kwargs: object) -> R:
    """``call(*args, **kwargs)``; an ``OSError`` becomes its backend error, with no context."""
    try:
        return call(*args, **kwargs)
    except OSError as error:
        failure = classify(error.errno)
    raise failure()


def component(name: str) -> bytes:
    """The raw bytes of one name: not empty, ``.`` or ``..``, no ``/`` or NUL, at most 255
    bytes; else :class:`Vanished` (before any system call)."""
    raw = b""
    if type(name) is str:
        try:
            raw = os.fsencode(name)
        except UnicodeEncodeError:
            raw = b""
    if (
        not raw
        or raw in (b".", b"..")
        or b"/" in raw
        or b"\x00" in raw
        or len(raw) > MAX_NAME_BYTES
    ):
        raise Vanished
    return raw


class Descriptors:
    """The descriptors one call opened; :meth:`close_all` runs in the caller's ``finally``."""

    def __init__(self) -> None:
        self.fds: list[int] = []

    def open(self, path: str | bytes, flags: int, dir_fd: int | None = None) -> int:
        fd = syscall(os.open, path, flags, dir_fd=dir_fd)
        self.fds.append(fd)
        return fd

    def adopt(self, fd: int) -> int:
        self.fds.append(fd)
        return fd

    def close_all(self) -> None:
        while self.fds:
            fd = self.fds.pop()
            try:
                os.close(fd)
            except OSError:
                continue


def kind_of(mode: int) -> Kind:
    if stat.S_ISREG(mode):
        return "file"
    if stat.S_ISDIR(mode):
        return "directory"
    if stat.S_ISLNK(mode):
        return "symlink"
    return "special"


def entry_of(status: os.stat_result, name: str, dev: int) -> Entry:
    return Entry(
        name=name,
        kind=kind_of(status.st_mode),
        file_id=status.st_ino,
        size=status.st_size,
        mtime_ns=status.st_mtime_ns,
        ctime_ns=status.st_ctime_ns,
        links=status.st_nlink,
        same_volume=status.st_dev == dev,
    )


@dataclass(frozen=True)
class Root:
    """The root as one contract call opened it: a descriptor the call owns and its identity, and
    the descriptors of ``/`` and every directory above the root, held open for the call
    (``ancestors``, ``/`` first; ``docs/work/M04-7.md`` criterion 4) with the root's ``path``."""

    fd: int
    dev: int
    ino: int
    ancestors: tuple[int, ...] = ()
    path: str = ""


def chain(scope: Descriptors, path: str) -> list[int]:
    """The descriptors of ``/`` and of each component of the absolute ``path``, in order."""
    fds = [scope.open("/", DIR_FLAGS)]
    for part in path.split("/")[1:]:
        fds.append(scope.open(component(part), DIR_FLAGS, dir_fd=fds[-1]))
    return fds


def open_root(path: str) -> Root:
    """The absolute ``path`` opened one component at a time from ``/``, each with
    ``O_NOFOLLOW | O_DIRECTORY``; the caller releases it with :func:`close_root`. Any failure is
    :class:`BackendFailure`."""
    scope = Descriptors()
    root: Root | None = None
    try:
        fds = chain(scope, path)
        status = syscall(os.fstat, fds[-1])
        if stat.S_ISDIR(status.st_mode):
            scope.fds.clear()  # every descriptor of the chain is handed over to the caller
            root = Root(fds[-1], status.st_dev, status.st_ino, tuple(fds[:-1]), path)
    except BackendError:
        root = None
    finally:
        scope.close_all()
    if root is None:
        raise BackendFailure
    return root


def close_root(root: Root) -> None:
    """Close the root's descriptor and its ancestors' (each once, errors ignored)."""
    for fd in (root.fd, *reversed(root.ancestors)):
        try:
            os.close(fd)
        except OSError:
            continue


def enter_root(scope: Descriptors, root: Root) -> tuple[int, int]:
    """A duplicate of the root descriptor owned by ``scope``, and the root's volume. It must still
    be the directory the call opened (a descriptor number reused after a cancelled call is not)."""
    fd = scope.adopt(syscall(os.dup, root.fd))
    status = syscall(os.fstat, fd)
    if not stat.S_ISDIR(status.st_mode) or (status.st_dev, status.st_ino) != (root.dev, root.ino):
        raise BackendFailure
    return fd, root.dev


def open_dir(scope: Descriptors, parent: int, name: str, dev: int) -> tuple[int, os.stat_result]:
    """The directory ``name`` in ``parent``, checked to be a directory on the root's volume."""
    fd = scope.open(component(name), DIR_FLAGS, dir_fd=parent)
    status = syscall(os.fstat, fd)
    if not stat.S_ISDIR(status.st_mode) or status.st_dev != dev:
        raise Vanished
    return fd, status


def _names(fd: int) -> list[str]:
    """The names in the directory ``fd``; :class:`TooLarge` past the entry limit."""
    names: list[str] = []
    too_many = False
    try:
        with os.scandir(fd) as listing:
            for item in listing:
                names.append(item.name)
                if len(names) > seam.MAX_DIRECTORY_ENTRIES:
                    too_many = True
                    break
    except OSError as error:
        failure = classify(error.errno)
    else:
        if too_many:
            raise TooLarge
        return names
    raise failure()


def list_entries(fd: int, dev: int) -> tuple[Entry, ...]:
    """Every entry of the directory ``fd``, each ``lstat``-ed in it (never followed)."""
    entries: list[Entry] = []
    for name in _names(fd):
        try:
            status = syscall(os.stat, component(name), dir_fd=fd, follow_symlinks=False)
        except Vanished:
            continue  # removed since it was listed
        entries.append(entry_of(status, name, dev))
    return tuple(entries)


def list_directory(root: Root, names: tuple[str, ...]) -> tuple[Entry, ...]:
    scope = Descriptors()
    try:
        fd, dev = enter_root(scope, root)
        for name in names:
            fd, _ = open_dir(scope, fd, name, dev)
        return list_entries(fd, dev)
    finally:
        scope.close_all()
