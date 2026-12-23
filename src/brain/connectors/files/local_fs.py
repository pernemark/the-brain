"""Contained directory access for the local backend (blocking; ``docs/work/M04-6.md`` criterion 4).

Every access is relative to a directory file descriptor and names exactly one component, checked
before any system call (:func:`component`). The root is opened once per contract call, one
component at a time from ``/`` (:func:`open_root`), so a symbolic link anywhere on its path, also
one swapped in above the root while the call runs, is never followed; every step of the call then
works on a duplicate of that descriptor whose ``(st_dev, st_ino)`` and mount id must be the root's
(:func:`enter_root`). Each further directory is opened with ``O_RDONLY | O_DIRECTORY | O_NOFOLLOW |
O_CLOEXEC`` from its parent's descriptor and checked, on that descriptor, to be a directory on the
root's volume (:func:`on_volume`): the root's ``st_dev`` and the root's mount, so a bind mount of
the same filesystem is refused too (``docs/work/M04-21.md``). A mount id that cannot be read never
passes. No path
string is joined, normalised or resolved here. Every ``OSError`` becomes a backend error raised
outside the ``except`` block (:func:`syscall`), and every descriptor a call opens is closed before
it returns (:class:`Descriptors`, in ``finally``).
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, replace

from brain.connectors.files import local_proc, mount_calc
from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    Kind,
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
class Volume:
    """The root's volume: its ``st_dev`` and its mount id (``None``, unknown, matches nothing)."""

    dev: int
    mnt: int | None


def on_volume(fd: int, status: os.stat_result, volume: Volume) -> bool:
    """Whether the open descriptor ``fd``, whose ``fstat`` is ``status``, is on ``volume``."""
    return status.st_dev == volume.dev and mount_calc.same_mount(
        volume.mnt, local_proc.mount_id(fd)
    )


@dataclass(frozen=True)
class Root:
    """The root as one contract call opened it: a descriptor the call owns and its identity, and
    the descriptors of ``/`` and every directory above the root, held open for the call
    (``ancestors``, ``/`` first; ``docs/work/M04-7.md`` criterion 4) with the root's ``path`` and
    mount id ``mnt``."""

    fd: int
    dev: int
    ino: int
    ancestors: tuple[int, ...] = ()
    path: str = ""
    mnt: int | None = None  # unknown: every step on this root is refused


def chain(scope: Descriptors, path: str) -> list[int]:
    """The descriptors of ``/`` and of each component of the absolute ``path``, in order."""
    fds = [scope.open("/", DIR_FLAGS)]
    for part in path.split("/")[1:]:
        fds.append(scope.open(component(part), DIR_FLAGS, dir_fd=fds[-1]))
    return fds


def open_root(path: str) -> Root:
    """The absolute ``path`` opened one component at a time from ``/``, each with
    ``O_NOFOLLOW | O_DIRECTORY``; the caller releases it with :func:`close_root`. Any failure, an
    unreadable mount id of the root included, is :class:`BackendFailure`."""
    scope = Descriptors()
    root: Root | None = None
    try:
        fds = chain(scope, path)
        status = syscall(os.fstat, fds[-1])
        mnt = local_proc.mount_id(fds[-1])
        if stat.S_ISDIR(status.st_mode) and mnt is not None:
            scope.fds.clear()  # every descriptor of the chain is handed over to the caller
            root = Root(fds[-1], status.st_dev, status.st_ino, tuple(fds[:-1]), path, mnt)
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


def enter_root(scope: Descriptors, root: Root) -> tuple[int, Volume]:
    """A duplicate of the root descriptor owned by ``scope``, and the root's volume. It must still
    be the directory the call opened (a descriptor number reused after a cancelled call is not)."""
    fd = scope.adopt(syscall(os.dup, root.fd))
    status = syscall(os.fstat, fd)
    volume = Volume(root.dev, root.mnt)
    if (
        not stat.S_ISDIR(status.st_mode)
        or status.st_ino != root.ino
        or not on_volume(fd, status, volume)
    ):
        raise BackendFailure
    return fd, volume


def open_dir(
    scope: Descriptors, parent: int, name: str, volume: Volume
) -> tuple[int, os.stat_result]:
    """The directory ``name`` in ``parent``, checked to be a directory on the root's volume."""
    fd = scope.open(component(name), DIR_FLAGS, dir_fd=parent)
    status = syscall(os.fstat, fd)
    if not stat.S_ISDIR(status.st_mode) or not on_volume(fd, status, volume):
        raise Vanished
    return fd, status


def found_entry(
    parent: int, name: str, listed: os.stat_result, volume: Volume, *, listing: bool
) -> Entry:
    """The entry ``name`` of ``parent``, ``lstat``-ed as ``listed``, with ``same_volume`` as its
    mount says (``docs/work/M04-21.md``, amendment items 2 and 3).

    A directory or a regular file on the root's ``st_dev`` is opened with ``O_PATH``, never for
    reading, and checked on that descriptor, closed again here: :class:`Vanished` when the name no
    longer gives what was ``lstat``-ed. Anything else is not opened and keeps the ``st_dev`` rule.
    When the open fails otherwise, a file that is :class:`Unreadable` is not on the volume and any
    other error is raised; a directory of a ``listing`` keeps the ``st_dev`` rule, because
    :func:`open_dir` checks its mount, or reports the error, before anything in it is listed."""
    entry = entry_of(listed, name, volume.dev)
    if not entry.same_volume or entry.kind not in ("directory", "file"):
        return entry
    o_path = getattr(os, "O_PATH", None)
    if type(o_path) is not int:
        raise BackendFailure
    flags = o_path | os.O_NOFOLLOW | os.O_CLOEXEC
    if entry.kind == "directory":
        flags |= os.O_DIRECTORY
    scope = Descriptors()
    try:
        failure: type[BackendError] | None = None
        try:
            fd = scope.open(component(name), flags, dir_fd=parent)
        except (Unreadable, BackendFailure) as error:
            failure = type(error)
        if failure is not None:
            if listing and entry.kind == "directory":
                return entry
            if entry.kind == "file" and failure is Unreadable:
                return replace(entry, same_volume=False)
            raise failure()
        status = syscall(os.fstat, fd)
        if (status.st_dev, status.st_ino, kind_of(status.st_mode)) != (
            listed.st_dev,
            listed.st_ino,
            entry.kind,
        ):
            raise Vanished
        return replace(entry, same_volume=on_volume(fd, status, volume))
    finally:
        scope.close_all()
