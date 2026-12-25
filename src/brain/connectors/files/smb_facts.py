"""Facts of a node read on its own checked handle, and the cache of directory facts of one group
(``docs/work/M04-25.md`` decisions 1 to 5 and 8).

A node is read with three requests: basic information, the descriptor, basic information again.
The read counts when both basic informations have the same ``ChangeTime`` and attributes. Any entry
made, removed or renamed in a directory moves its ``ChangeTime``, so a directory is read again on
the same handle, at most :data:`MAX_READS` times, until nothing moved (``docs/work/M12-43.md``). A
read during which something moved never counts, whatever it found: access swapped and swapped back
around the descriptor looks the same twice. A file, and a directory at the confirmation of a
group, is read once. A request that fails ends it at once.

:class:`Facts` lives for one group of files (``groups``): the backend makes it when the group
begins and drops it when the group ends, whatever ended it. It holds, for each directory by its
full path from the share root, the id, ``ChangeTime`` and attributes of the first checked open,
and the descriptor once ``access`` has asked for it. ``stat_path`` and ``read_file`` never ask for
one: a directory the platform may search but whose descriptor it may not read must not look closed.
No fact of a file, no content, no listing, no handle and no error is held; a directory that failed
is read again for the next file.

Nothing read with the cache counts before :meth:`Facts.confirm` says so. It opens every directory
held once more with all checks of ``smb_paths`` and asks for the same id, ``ChangeTime``,
attributes and descriptor. The ``ChangeTime`` is the sign of a swap that was undone: an entry
added, removed or renamed moves that of its directory. When all are equal, each directory was as
held from its first read to its confirmation, and every use lies between the two. That rests on a
``ChangeTime`` that moves and that no client sets (see the package docstring, "Windows servers");
one that is no time, such as 0, never confirms a group. A group that holds no directory, because
none could be read, is confirmed without a request: ``permission_group`` then asks for the share
root itself.

The descriptors held take at most :data:`MAX_HELD_BYTES` (``docs/work/M04-28.md``): somebody who can
write to the share decides how many and how long they are. Before one would pass the limit, all
are dropped, none is held again, and the group is not confirmed, so it is done again without the
cache. ``Seen`` is not counted: three integers a directory.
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

MAX_READS = 8  # of one directory on one handle
MAX_HELD_BYTES = 16 * 1024 * 1024  # 256 of the largest descriptors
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


def _described(
    paths: Paths, handle: Handle, kind: NodeKind, reads: int
) -> tuple[Seen, NtNodeAccess]:
    """The first of at most ``reads`` reads of ``handle`` during which nothing moved, else
    :class:`Vanished`. A read that moved gives nothing, not even something to compare with."""
    for _ in range(reads):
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
            continue
        ctime = names.filetime_ns(second.change)
        if ctime is None:
            break
        seen = Seen(handle.index, second.change, second.attributes)
        return seen, NtNodeAccess(kind, handle.index, ctime, second.attributes, descriptor or None)
    raise Vanished()


def node(paths: Paths, handle: Handle, kind: NodeKind) -> NtNodeAccess:
    """The access facts of the node behind ``handle``, unchanged while they were read."""
    return _described(paths, handle, kind, MAX_READS if kind == "directory" else 1)[1]


class Facts:
    def __init__(self, paths: Paths) -> None:
        self._paths = paths
        self._seen: dict[Full, Seen] = {}
        self._nodes: dict[Full, NtNodeAccess] = {}
        self._held = 0  # the bytes of the descriptors in ``_nodes``
        self._over = False  # they would have passed the limit: none is held any more
        self._changed = False  # a directory differed, or over: the group cannot be confirmed

    def _look(self, full: Full, expect: int | None = None) -> Seen:
        handle = self._paths.open_full(full, "directory", ATTRIBUTES, expect)
        try:
            found = basic(self._paths, handle.handle)
        except BackendError:
            # The one request ``stat_path`` and ``read_file`` do not make without the cache: its
            # failure must not make a path look gone, so the group is done again.
            self._changed = True
            raise
        finally:
            close_quietly(self._paths.wire, handle.handle)
        if names.filetime_ns(found.change) is None:
            self._changed = True  # no time: two of them are equal and would tell nothing
        return Seen(handle.index, found.change, found.attributes)

    def _describe(
        self, full: Full, reads: int, expect: int | None = None
    ) -> tuple[Seen, NtNodeAccess]:
        handle = self._paths.open_full(full, "directory", DESCRIBE, expect)
        try:
            return _described(self._paths, handle, "directory", reads)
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
            described = self._nodes.get(full)
            if described is None:
                seen, described = self._describe(full, MAX_READS)
                if self._seen.setdefault(full, seen) != seen:
                    self._changed = True
                self._hold(full, described)
            found.append(described)
        return found

    def _hold(self, full: Full, described: NtNodeAccess) -> None:
        """Keep ``described`` for the group's next files, within the limit."""
        if self._over:
            return
        size = len(described.descriptor or b"")
        if self._held + size > MAX_HELD_BYTES:
            self._nodes.clear()
            self._over = self._changed = True
            return
        self._held += size
        self._nodes[full] = described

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
        return self._describe(full, 1, seen.index) == (seen, held)
