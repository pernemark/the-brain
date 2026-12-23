"""Verified, bounded reads of one regular file for the local backend (blocking;
``docs/work/M04-6.md`` criteria 4 and 7).

The steps, each a module function so tests can drive a race between two of them:

1. a duplicate of the call's root descriptor and every directory on the path (``local_fs``);
2. :func:`open_path`: the last name with ``O_PATH | O_NOFOLLOW | O_CLOEXEC``; ``fstat`` must show
   a regular file with the requested id and one link, on the root's volume and mount
   (``local_fs.on_volume``, on this descriptor; ``docs/work/M04-21.md``);
3. :func:`reopen`: ``/proc/self/fd/<n>`` of that descriptor with ``O_RDONLY | O_NOCTTY |
   O_CLOEXEC``, so nothing but the checked regular file is ever opened for reading (a FIFO or
   device swapped in is never opened and never blocks); :func:`check_reading` requires the same
   ``(st_dev, st_ino)``, a regular file and one link, and the size is compared with the limit
   before any read;
4. :func:`read_bounded`: at most ``max_bytes + 1`` bytes in all;
5. the size and times on the reading descriptor must be unchanged (no torn read), and
   :func:`recheck` looks every segment up again from the root descriptor: each must still give the
   ``(st_dev, st_ino)`` of the descriptor used for it, so a directory moved out of the root during
   the read discards the content.

Without ``O_PATH`` or ``/proc/self/fd`` the read fails (:class:`BackendFailure`); there is no
weaker fallback.
"""

from __future__ import annotations

import os
import stat

from brain.connectors.files.backend import (
    BackendError,
    BackendFailure,
    Entry,
    FileRead,
    TooLarge,
    Unreadable,
    Vanished,
)
from brain.connectors.files.local_fs import (
    Descriptors,
    Root,
    Volume,
    component,
    enter_root,
    entry_of,
    found_entry,
    on_volume,
    open_dir,
    syscall,
)

READ_FLAGS = os.O_RDONLY | os.O_NOCTTY | os.O_CLOEXEC
CHUNK_BYTES = 1024 * 1024
PROC_FD = "/proc/self/fd/"


def open_path(
    scope: Descriptors, parent: int, name: str, file_id: int, volume: Volume
) -> tuple[int, os.stat_result]:
    o_path = getattr(os, "O_PATH", None)
    if type(o_path) is not int:
        raise BackendFailure
    fd = scope.open(component(name), o_path | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    status = syscall(os.fstat, fd)
    if (
        not stat.S_ISREG(status.st_mode)
        or status.st_ino != file_id
        or status.st_nlink != 1
        or not on_volume(fd, status, volume)
    ):
        raise Vanished
    return fd, status


def reopen(scope: Descriptors, path_fd: int) -> int:
    """A reading descriptor for the file behind the ``O_PATH`` descriptor ``path_fd``."""
    denied = False
    try:
        return scope.open(f"{PROC_FD}{path_fd}", READ_FLAGS)
    except Unreadable:
        denied = True
    except BackendError:
        denied = False
    if denied:
        raise Unreadable
    raise BackendFailure  # no /proc/self/fd: fail closed


def check_reading(fd: int, opened: os.stat_result) -> os.stat_result:
    status = syscall(os.fstat, fd)
    if (
        not stat.S_ISREG(status.st_mode)
        or (status.st_dev, status.st_ino) != (opened.st_dev, opened.st_ino)
        or status.st_nlink != 1
    ):
        raise Vanished
    return status


def read_bounded(fd: int, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    limit = max_bytes + 1
    while total < limit:
        chunk = syscall(os.read, fd, min(CHUNK_BYTES, limit - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise TooLarge
    return b"".join(chunks)


def _same(status: os.stat_result, expected: os.stat_result) -> bool:
    return (status.st_dev, status.st_ino) == (expected.st_dev, expected.st_ino)


def recheck(root_fd: int, path: list[tuple[str, int, os.stat_result]]) -> None:
    """Each ``(name, descriptor, status)`` on the path is still what its parent holds."""
    parent = root_fd
    for name, fd, expected in path:
        status = syscall(os.stat, component(name), dir_fd=parent, follow_symlinks=False)
        if not _same(status, expected):
            raise Vanished
        parent = fd


def _unchanged(before: os.stat_result, after: os.stat_result) -> bool:
    return (before.st_size, before.st_mtime_ns, before.st_ctime_ns) == (
        after.st_size,
        after.st_mtime_ns,
        after.st_ctime_ns,
    )


def stat_entry(root: Root, names: tuple[str, ...]) -> Entry:
    """Step 1, an ``lstat`` of the last name in its directory, its mount
    (``local_fs.found_entry``), and the re-lookup of step 5 for the directories
    (``ShareBackend.stat_path``); nothing is opened for reading but those directories."""
    if not names:
        raise Vanished
    for name in names:  # every name refused before any system call (M04-20 criterion 6)
        component(name)
    scope = Descriptors()
    try:
        root_fd, volume = enter_root(scope, root)
        path: list[tuple[str, int, os.stat_result]] = []
        parent = root_fd
        for name in names[:-1]:
            parent, status = open_dir(scope, parent, name, volume)
            path.append((name, parent, status))
        found = syscall(os.stat, component(names[-1]), dir_fd=parent, follow_symlinks=False)
        entry = found_entry(parent, names[-1], found, volume, listing=False)
        recheck(root_fd, path)
        return entry
    finally:
        scope.close_all()


def read_file(root: Root, names: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
    if not names:
        raise Vanished
    scope = Descriptors()
    try:
        root_fd, volume = enter_root(scope, root)
        path: list[tuple[str, int, os.stat_result]] = []
        parent = root_fd
        for name in names[:-1]:
            parent, status = open_dir(scope, parent, name, volume)
            path.append((name, parent, status))
        path_fd, opened = open_path(scope, parent, names[-1], file_id, volume)
        path.append((names[-1], path_fd, opened))
        read_fd = reopen(scope, path_fd)
        before = check_reading(read_fd, opened)
        if before.st_size > max_bytes:
            raise TooLarge
        content = read_bounded(read_fd, max_bytes)
        after = check_reading(read_fd, opened)
        if not _unchanged(before, after):
            raise Vanished  # changed during the read
        recheck(root_fd, path)
        return FileRead(content, entry_of(after, names[-1], volume.dev))
    finally:
        scope.close_all()
