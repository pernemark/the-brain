"""Facts of a node read on its own checked handle, and the cache of directory facts of one group
(``docs/work/M04-25.md`` decisions 1 to 5 and 8).

:class:`Facts` lives for one group of files (``groups``): the backend makes it when the group
begins and drops it when the group ends, whatever ended it. It holds, for each directory by its
full path from the share root, the id, ``ChangeTime`` and attributes of the first checked open,
and the descriptor once ``access`` has asked for it. ``stat_path`` never asks for one: a directory
the platform may search but whose descriptor it may not read must not look closed. No fact of a
file, no listing, no handle and no error is held; a directory that failed is read again for the
next file.

Nothing read with the cache counts before :meth:`Facts.confirm` says so. It opens every directory
held once more with all checks of ``smb_paths`` and asks for the same id, ``ChangeTime``,
attributes and descriptor. The ``ChangeTime`` is the sign of a swap that was undone: an entry
added, removed or renamed moves that of its directory. When all are equal, each directory was as
held from its first read to its confirmation, and every use lies between the two.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.connectors.files import smb_info_calc as info
from brain.connectors.files import smb_names_policy as names
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import BackendError, BackendFailure, NtNodeAccess, Vanished
from brain.connectors.files.smb_paths import (
    ATTRIBUTES,
    DESCRIBE,
    Handle,
    NodeKind,
    Paths,
    call,
    close_quietly,
)

Full = tuple[str, ...]


@dataclass(frozen=True)
class Seen:
    """What tells two states of a directory apart, besides its descriptor."""

    index: int
    change: int
    attributes: int


def basic(paths: Paths, handle: bytes) -> info.Basic:
    found = info.basic(call(paths.wire.query_info, handle, w.INFO_FILE, w.FILE_BASIC, 64))
    if found is None:
        raise BackendFailure()
    return found


def _described(paths: Paths, handle: Handle, kind: NodeKind) -> tuple[Seen, NtNodeAccess]:
    first = basic(paths, handle.handle)
    descriptor = call(
        paths.wire.query_info,
        handle.handle,
        w.INFO_SECURITY,
        0,
        w.DESCRIPTOR_LIMIT,
        w.OWNER_GROUP_DACL,
    )
    second = basic(paths, handle.handle)
    if first.change != second.change or first.attributes != second.attributes:
        raise Vanished()
    ctime = names.filetime_ns(second.change)
    if ctime is None:
        raise Vanished()
    seen = Seen(handle.index, second.change, second.attributes)
    return seen, NtNodeAccess(kind, handle.index, ctime, second.attributes, descriptor or None)


def node(paths: Paths, handle: Handle, kind: NodeKind) -> NtNodeAccess:
    """The access facts of the node behind ``handle``, unchanged while they were read."""
    return _described(paths, handle, kind)[1]


class Facts:
    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._seen: dict[Full, Seen] = {}
        self._nodes: dict[Full, NtNodeAccess] = {}
        self._changed = False  # a directory already differed: the group cannot be confirmed

    def _look(self, full: Full, expect: int | None = None) -> Seen:
        handle = self._paths.open_full(full, "directory", ATTRIBUTES, expect)
        try:
            found = basic(self._paths, handle.handle)
        except BackendError:
            # The one request ``stat_path`` does not make without the cache: its failure must not
            # make a path look gone, so the group is done again.
            self._changed = True
            raise
        finally:
            close_quietly(self._paths.wire, handle.handle)
        return Seen(handle.index, found.change, found.attributes)

    def _describe(self, full: Full, expect: int | None = None) -> tuple[Seen, NtNodeAccess]:
        handle = self._paths.open_full(full, "directory", DESCRIBE, expect)
        try:
            return _described(self._paths, handle, "directory")
        finally:
            close_quietly(self._paths.wire, handle.handle)

    def _directories(self, below: Full) -> list[Full]:
        full = self._paths.full(below)
        return [full[:depth] for depth in range(len(full) + 1)]

    def parent_id(self, below: Full) -> int:
        """The id of the directory ``below``, it and each one above it checked in this group."""
        directories = self._directories(below)
        for full in directories:
            if full not in self._seen:
                self._seen[full] = self._look(full)
        return self._seen[directories[-1]].index

    def nodes(self, below: Full) -> list[NtNodeAccess]:
        """The access facts of each directory from the share root to ``below``."""
        found: list[NtNodeAccess] = []
        for full in self._directories(below):
            if full not in self._nodes:
                seen, described = self._describe(full)
                if self._seen.setdefault(full, seen) != seen:
                    self._changed = True
                self._nodes[full] = described
            found.append(self._nodes[full])
        return found

    def confirm(self) -> bool:
        """Whether every directory held is still exactly as it was held. ``BackendFailure`` is
        the call's failure; any other error means no."""
        failed = False
        try:
            return not self._changed and all(self._same(full) for full in self._seen)
        except BackendFailure:
            failed = True
        except BackendError:
            pass
        if failed:
            raise BackendFailure()
        return False

    def _same(self, full: Full) -> bool:
        seen, held = self._seen[full], self._nodes.get(full)
        if held is None:
            return self._look(full, seen.index) == seen
        return self._describe(full, seen.index) == (seen, held)
