"""The listing of one directory for the local backend (blocking; ``docs/work/M04-6.md`` criterion
4), on the contained descriptors of ``local_fs``: the names of the directory's own descriptor, at
most ``backend.MAX_DIRECTORY_ENTRIES``, each looked up in it and never followed.
"""

from __future__ import annotations

import os

from brain.connectors.files import backend as seam
from brain.connectors.files.backend import Entry, TooLarge, Vanished
from brain.connectors.files.local_fs import (
    Descriptors,
    Root,
    Volume,
    classify,
    component,
    enter_root,
    found_entry,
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


def list_entries(fd: int, volume: Volume) -> tuple[Entry, ...]:
    """Every entry of the directory ``fd``, each ``lstat``-ed in it (never followed). A
    directory or a regular file has ``same_volume`` only on the root's mount too
    (:func:`local_fs.found_entry`)."""
    entries: list[Entry] = []
    for name in _names(fd):
        try:
            status = syscall(os.stat, component(name), dir_fd=fd, follow_symlinks=False)
            entry = found_entry(fd, name, status, volume, listing=True)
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
