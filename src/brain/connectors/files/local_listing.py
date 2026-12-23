"""The listing of one directory for the local backend (blocking; ``docs/work/M04-6.md`` criterion
4), on the contained descriptors of ``local_fs``: the names of the directory's own descriptor, at
most ``backend.MAX_DIRECTORY_ENTRIES``, each looked up in it and never followed.
"""

from __future__ import annotations

import os
from dataclasses import replace

from brain.connectors.files import backend as seam
from brain.connectors.files.backend import BackendFailure, Entry, TooLarge, Unreadable, Vanished
from brain.connectors.files.local_fs import (
    Descriptors,
    Root,
    Volume,
    classify,
    component,
    enter_root,
    entry_of,
    on_volume,
    open_dir,
    syscall,
)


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


def _directory_on_volume(parent: int, name: str, listed: os.stat_result, volume: Volume) -> bool:
    """Whether the directory ``name``, ``lstat``-ed as ``listed``, is on ``volume``: checked on an
    ``O_PATH`` descriptor of it, closed again here. :class:`Vanished` when the name no longer
    gives that directory. One already on another ``st_dev`` is not opened. One that cannot be
    opened keeps the ``st_dev`` rule, so the walk's own ``open_dir``, which checks the mount on the
    descriptor it lists, reports the error (or refuses it)."""
    if listed.st_dev != volume.dev:
        return False
    o_path = getattr(os, "O_PATH", None)
    if type(o_path) is not int:
        raise BackendFailure
    scope = Descriptors()
    try:
        flags = o_path | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC
        try:
            fd = scope.open(component(name), flags, dir_fd=parent)
        except (Unreadable, BackendFailure):
            return True
        status = syscall(os.fstat, fd)
        if (status.st_dev, status.st_ino) != (listed.st_dev, listed.st_ino):
            raise Vanished
        return on_volume(fd, status, volume)
    finally:
        scope.close_all()


def list_entries(fd: int, volume: Volume) -> tuple[Entry, ...]:
    """Every entry of the directory ``fd``, each ``lstat``-ed in it (never followed). A directory
    has ``same_volume`` only on the root's mount too; any other entry is checked for its mount
    when it is opened (``local_read.open_path``)."""
    entries: list[Entry] = []
    for name in _names(fd):
        try:
            status = syscall(os.stat, component(name), dir_fd=fd, follow_symlinks=False)
            entry = entry_of(status, name, volume.dev)
            if entry.kind == "directory":
                same = _directory_on_volume(fd, name, status, volume)
                entry = replace(entry, same_volume=same)
        except Vanished:
            continue  # removed or replaced since it was listed
        entries.append(entry)
    return tuple(entries)


def list_directory(root: Root, names: tuple[str, ...]) -> tuple[Entry, ...]:
    scope = Descriptors()
    try:
        fd, volume = enter_root(scope, root)
        for name in names:
            fd, _ = open_dir(scope, fd, name, volume)
        return list_entries(fd, volume)
    finally:
        scope.close_all()
