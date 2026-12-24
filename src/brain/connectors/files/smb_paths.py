"""SMB containment: opening by path, the checks on every handle, the chain re-check
(``docs/work/M04-20.md`` decision 6).

SMB2 has no open relative to a handle, so every directory on a path (the share root, each
component of ``share_path``, each directory of the item's path) is opened in turn by its
share-relative, ``\\``-joined path, always with ``FILE_OPEN_REPARSE_POINT`` and the directory or
non-directory option. Right after each open, on that handle:

- the attributes show the expected kind and no ``FILE_ATTRIBUTE_REPARSE_POINT``;
- the handle's reported name is the share root's reported name joined with the requested path
  (``smb_names_policy.name_matches``): a server that traversed a junction on an intermediate
  component reports the junction's target and is refused;
- the volume serial is the share root's;
- its ``IndexNumber`` is the one expected (the file's ``file_id``, or the directory's id from the
  first pass when re-checking); a file also has ``NumberOfLinks`` 1, and an id of 0 is refused.

Within a group of a pass the first pass over the directories and the re-check are shared by the
group's files (``smb_facts``, ``docs/work/M04-25.md``).

A failed check is :class:`Vanished`; a status is mapped by ``smb_status_policy``; any other wire
failure is :class:`BackendFailure`. Each is raised outside the ``except`` block, so no library or
wire exception is chained. Every handle opened here is closed before the call returns.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from brain.connectors.files import smb_info_calc as info
from brain.connectors.files import smb_names_policy as names
from brain.connectors.files import smb_status_policy as statuses
from brain.connectors.files import smb_wire as w
from brain.connectors.files.backend import BackendFailure, Vanished

NodeKind = Literal["directory", "file"]
ATTRIBUTES = w.FILE_READ_ATTRIBUTES
DESCRIBE = w.FILE_READ_ATTRIBUTES | w.READ_CONTROL
LIST = w.FILE_READ_ATTRIBUTES | w.FILE_READ_DATA
READ = w.FILE_READ_ATTRIBUTES | w.FILE_READ_DATA


class Aliased(Vanished):
    """The handle reports another name than the one asked for: a server's alias for a name it
    does not show as it is (Samba's mangled names), or something traversed on the way."""


def call[R](step: Callable[..., R], *args: object) -> R:
    """``step(*args)`` with wire errors turned into backend errors, unchained."""
    status: int | None = None
    try:
        return step(*args)
    except w.WireStatus as error:
        status = error.status
    except w.WireFailure:
        status = None
    raise BackendFailure() if status is None else statuses.error(status)


@dataclass(frozen=True)
class Root:
    """What the share root's own handle reported, once per connection."""

    name: str
    name_class: int
    serial: int
    share_path: tuple[str, ...]


@dataclass(frozen=True)
class Handle:
    handle: bytes
    index: int
    created: info.Created
    links: int


def _query(wire: w.Wire, handle: bytes, kind: int, klass: int, limit: int) -> bytes:
    return call(wire.query_info, handle, kind, klass, limit)


def close_quietly(wire: w.Wire, handle: bytes) -> None:
    with contextlib.suppress(w.WireStatus, w.WireFailure):  # released with the call anyway
        wire.close(handle)


def _name_class(wire: w.Wire, handle: bytes) -> tuple[int, str | None]:
    status: int | None = None
    try:
        buffer = wire.query_info(handle, w.INFO_FILE, w.FILE_NORMALIZED_NAME, w.NAME_LIMIT)
        return w.FILE_NORMALIZED_NAME, info.name(buffer)
    except w.WireStatus as error:
        status = error.status
    except w.WireFailure:
        status = None
    if status not in statuses.NAME_CLASS_REFUSED:
        raise BackendFailure()
    buffer = _query(wire, handle, w.INFO_FILE, w.FILE_NAME, w.NAME_LIMIT)
    return w.FILE_NAME, info.name(buffer)


def _serial(wire: w.Wire, handle: bytes) -> int | None:
    return info.volume_serial(_query(wire, handle, w.INFO_FILESYSTEM, w.FS_VOLUME, w.SMALL_LIMIT))


def record_root(wire: w.Wire, share_path: tuple[str, ...]) -> Root:
    """Open the share root and record its reported name, name class and volume serial."""
    created = call(wire.create, "", ATTRIBUTES, w.FILE_OPEN_REPARSE_POINT | w.FILE_DIRECTORY_FILE)
    try:
        attributes = created.attributes
        if names.kind(attributes) != "directory":
            raise Vanished()
        klass, name = _name_class(wire, created.file_id)
        serial = _serial(wire, created.file_id)
        if name is None or serial is None:
            raise Vanished()
        return Root(name, klass, serial, share_path)
    finally:
        close_quietly(wire, created.file_id)


class Paths:
    def __init__(self, wire: w.Wire, root: Root) -> None:
        self.wire = wire
        self.root = root

    def full(self, below: tuple[str, ...]) -> tuple[str, ...]:
        return (*self.root.share_path, *below)

    def _reported(self, handle: bytes) -> str | None:
        """The handle's name; a status (refused, oversized) is a failed check (``Vanished``)."""
        status: int | None = None
        try:
            buffer = self.wire.query_info(handle, w.INFO_FILE, self.root.name_class, w.NAME_LIMIT)
            return info.name(buffer)
        except w.WireStatus as error:
            status = error.status
        except w.WireFailure:
            status = None
        raise BackendFailure() if status is None else Vanished()

    def _check(
        self, handle: bytes, full: tuple[str, ...], kind: NodeKind, any_links: bool
    ) -> tuple[int, int]:
        wire, root = self.wire, self.root
        reported = self._reported(handle)
        split = min(len(root.share_path), len(full))
        if reported is None or not names.name_matches(
            reported, root.name, full[:split], full[split:]
        ):
            raise Aliased()
        if _serial(wire, handle) != root.serial:
            raise Vanished()
        index = info.internal(_query(wire, handle, w.INFO_FILE, w.FILE_INTERNAL, w.SMALL_LIMIT))
        if not index:
            raise Vanished()
        if kind == "directory":
            return index, 0
        standard = info.standard(_query(wire, handle, w.INFO_FILE, w.FILE_STANDARD, w.SMALL_LIMIT))
        if standard is None or standard.directory or standard.links < 1:
            raise Vanished()
        if standard.links != 1 and not any_links:
            raise Vanished()
        return index, standard.links

    def open(
        self,
        below: tuple[str, ...],
        kind: NodeKind,
        access: int,
        expect: int | None = None,
        any_links: bool = False,
    ) -> Handle:
        """The checked handle of ``below`` (raw names under the configured root); the caller
        closes it. ``any_links`` (a listing's facts only) reports a file's link count instead of
        refusing one other than 1."""
        return self.open_full(self.full(below), kind, access, expect, any_links)

    def open_full(
        self,
        full: tuple[str, ...],
        kind: NodeKind,
        access: int,
        expect: int | None,
        any_links: bool = False,
    ) -> Handle:
        """The checked handle of ``full`` (components from the share root)."""
        if not all(names.component_ok(name) for name in full):
            raise Vanished()
        option = w.FILE_DIRECTORY_FILE if kind == "directory" else w.FILE_NON_DIRECTORY_FILE
        created = call(
            self.wire.create, names.share_relative(full), access, w.FILE_OPEN_REPARSE_POINT | option
        )
        try:
            if names.kind(created.attributes) != kind:
                raise Vanished()
            index, links = self._check(created.file_id, full, kind, any_links)
            if expect is not None and index != expect:
                raise Vanished()
        except BaseException:
            close_quietly(self.wire, created.file_id)
            raise
        return Handle(created.file_id, index, created, links)

    def walk[T](
        self,
        below: tuple[str, ...],
        access: int,
        visit: Callable[[Handle, NodeKind], T],
        expect: list[int] | None = None,
    ) -> list[T]:
        """Open each directory from the share root to ``below`` in turn, check it, ``visit`` it
        and close it; ``expect`` holds the ids of an earlier pass (the re-check)."""
        full = self.full(below)
        if expect is not None and len(expect) != len(full) + 1:
            raise Vanished()
        results: list[T] = []
        for depth in range(len(full) + 1):
            wanted = None if expect is None else expect[depth]
            handle = self.open_full(full[:depth], "directory", access, wanted)
            try:
                results.append(visit(handle, "directory"))
            finally:
                close_quietly(self.wire, handle.handle)
        return results

    def chain(self, below: tuple[str, ...], access: int = ATTRIBUTES) -> list[int]:
        """The ids of every directory from the share root to ``below``."""
        return self.walk(below, access, lambda handle, _kind: handle.index)

    def recheck(self, below: tuple[str, ...], ids: list[int]) -> None:
        """Every directory on the path again, each with the id it had (else :class:`Vanished`)."""
        self.walk(below, ATTRIBUTES, lambda handle, _kind: handle.index, ids)
