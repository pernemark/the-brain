"""The backend seam of the file-share connector (``docs/work/M04-6.md`` criterion 3, D7).

A backend lists directories and reads regular files of one share, addressed from the share's root
by the raw names it listed. The connector depends only on what is defined here; the local
directory backend (``local_backend``) is the first implementation and the SMB backend
(``smb_backend``, ``docs/work/M04-20.md``) the second.
``tests/connectors/files/backend_conformance.py`` holds the properties every backend keeps:

- it never follows a symbolic link or reparse point and never resolves a name outside the root;
- it never opens anything but a regular file for reading; an SMB server may report a FIFO as a
  plain file, and the SMB backend may then send a read open for it, which ends as
  :class:`Vanished` or :class:`Unreadable` with no content (``docs/work/M04-20.md``, amendment
  of 2026-12-22);
- it verifies ``file_id`` and volume on the opened handle, and refuses a link count other than 1;
- it reads at most ``max_bytes + 1`` bytes and reports a file changed or moved during the read;
- it releases every handle before a call returns, also on error and cancellation;
- ``access`` reports the owner, group, mode, ACL and mount of every node from ``/`` to the file
  as observed on that node's own handle, under the same containment (``docs/work/M04-7.md``);
  ``root_access`` the same for ``/`` down to the root. The SMB backend reports each node's NT
  security descriptor instead (:class:`NtItemAccess`, from the share root down);
- ``stat_path`` reports the entry at a path as a listing would (never followed), under the same
  containment, without opening it for reading (``docs/work/M04-8.md`` decision 3).

Errors are the classes below. They carry no text and no arguments; the connector maps them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol

from brain.connectors.files import config_policy, roots_policy
from brain.connectors.files.errors import RootUnavailable
from brain.core.connector_api import Source

Kind = Literal["file", "directory", "symlink", "special"]
MAX_FILE_ID = 2**64 - 1
# A directory with more entries is not listed (``TooLarge``); the walk records it skipped.
MAX_DIRECTORY_ENTRIES = 100_000


class BackendError(Exception):
    """Base of the backend errors: no text, no arguments."""

    def __init__(self) -> None:
        super().__init__()


class Unreadable(BackendError):
    """Permission denied to the platform's own account."""


class Vanished(BackendError):
    """Not found; not a directory or not a regular file where one is needed; a link where none is
    allowed; ``file_id`` or volume mismatch; link count not 1; moved or changed during the read."""


class TooLarge(BackendError):
    """A file over ``max_bytes``, or a directory over :data:`MAX_DIRECTORY_ENTRIES` entries."""


class BackendFailure(BackendError):
    """Anything else, including a root that cannot be opened."""


@dataclass(frozen=True)
class Entry:
    """One directory entry as the backend observed it (never following a link).

    ``name`` is exactly the ``str`` the backend listed (it may hold lone surrogates for bytes that
    are not UTF-8). ``same_volume`` is True when the entry lies on the root's volume.
    """

    name: str
    kind: Kind
    file_id: int
    size: int
    mtime_ns: int
    ctime_ns: int
    links: int
    same_volume: bool


@dataclass(frozen=True)
class FileRead:
    """The bytes read (at most ``max_bytes``) and the file as observed on the opened handle."""

    content: bytes
    entry: Entry


@dataclass(frozen=True)
class NodeAccess:
    """The access facts of one node (``docs/work/M04-7.md`` decision 6), as observed on its own
    descriptor: owner and group ids, the permission bits (``st_mode & 0o777``), ``ctime_ns``, the
    raw ``system.posix_acl_access`` value (``None`` when there is none or the filesystem has no
    ACLs), whether another access-control mechanism is present on it, and its mount id."""

    kind: Literal["directory", "file"]
    uid: int
    gid: int
    mode: int
    ctime_ns: int
    acl: bytes | None
    other_mechanism: bool
    mount_id: int | None
    # Whether ``ctime`` stood still during the read that counted (``docs/work/M12-105.md``).
    quiet: bool = field(default=True, compare=False)


@dataclass(frozen=True)
class ItemAccess:
    """Everything the connector computes a file's evidence from (decision 6). ``nodes`` holds
    ``/`` first, every directory down to the share root, every directory of the path, and the
    file last. Facts only: parsing and the principal calculation are the connector's."""

    uid_map: str | None
    gid_map: str | None
    mountinfo: str | None
    overflow_uid: int | None
    overflow_gid: int | None
    nodes: tuple[NodeAccess, ...]
    # Whether every node was, by the backend's own look, as read at one moment (``access`` only).
    at_one_moment: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class NtNodeAccess:
    """One node of an SMB path as observed on its own checked handle (``docs/work/M04-20.md``
    decision 8): ``attributes`` are its ``FileAttributes``; ``descriptor`` is the raw
    self-relative security descriptor (owner, group, DACL), at most 65536 bytes, or ``None`` when
    the server returned none."""

    kind: Literal["directory", "file"]
    file_id: int
    ctime_ns: int
    attributes: int
    descriptor: bytes | None


@dataclass(frozen=True)
class NtItemAccess:
    """The share root first, each directory of ``share_path``, each directory of the item's path
    and the file last (``root_access``: down to the configured root)."""

    nodes: tuple[NtNodeAccess, ...]


class ShareBackend(Protocol):
    @property
    def clock_margin_ns(self) -> int:
        """How far the backend's clock may lag the clock that sets ``ctime`` (nanoseconds)."""
        ...

    @property
    def group_confirms(self) -> bool:
        """Whether a confirmed group proves that what ``access`` gave in it held at one moment."""
        ...

    async def now_ns(self) -> int:
        """The clock ``ctime_ns`` is compared with."""
        ...

    async def list_directory(self, path: tuple[str, ...]) -> tuple[Entry, ...]:
        """The entries of the directory reached from the root by these raw names, unsorted."""
        ...

    async def read_file(self, path: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
        """The content of the regular file at ``path`` whose id is ``file_id``."""
        ...

    async def access(self, path: tuple[str, ...], file_id: int) -> ItemAccess | NtItemAccess:
        """The access facts of the regular file at ``path`` whose id is ``file_id`` and of every
        directory from ``/`` to its parent, under the same containment as ``read_file``; the
        file is never opened for reading."""
        ...

    async def root_access(self) -> ItemAccess | NtItemAccess:
        """The access facts of ``/``, every directory above the root and the root itself (the
        root last), as ``access`` reads them; every node is a directory."""
        ...

    async def stat_path(self, path: tuple[str, ...]) -> Entry:
        """The entry at ``path`` (raw names from the root) as ``list_directory`` would give it,
        never following a link and opening nothing for reading but the directories on the way.
        :class:`Vanished` when there is none or a directory on the way is gone or is not one (or
        a name containment refuses), :class:`Unreadable` when the platform may not search one."""
        ...

    async def begin_group(self) -> None:
        """Begin a group of files (``groups``, ``docs/work/M04-25.md``): until it ends, ``access``,
        ``stat_path`` and ``read_file`` may take the directories above a file from an earlier read
        of the group, and nothing they return counts until the group is confirmed. No other call
        uses it."""
        ...

    async def end_group(self, confirm: bool = True) -> bool:
        """End the group and forget its facts; whether all of them held until now. ``False``: what
        was read in the group must be read again outside one. With ``confirm`` false (the group
        failed) nothing is read. Raises :class:`BackendFailure` only."""
        ...


@asynccontextmanager
async def open_backend(source: Source) -> AsyncIterator[ShareBackend]:
    """The backend ``source.config["backend"]`` names, released on exit (also on error and
    cancellation). Raises the connector's config error for a configuration it refuses.

    For the local backend the configured root is checked against the operator's local roots
    (``source.local_roots.check``, ``docs/work/M04-10.md`` decision 2) with exactly the string that
    will be opened, before any I/O on it: a root outside the list raises the core's
    ``LocalRootRefused``, unchanged. For ``backend = "smb"`` it opens one SMB connection, session
    and tree for the call (``smb_backend.open_smb``)."""
    config = config_policy.parse(source.config)
    if config.smb is not None:
        # The SMB backend opens no local path and makes no ``check`` call (M04-10 decision 2).
        from brain.connectors.files import smb_backend

        async with smb_backend.open_smb(source, config.smb) as smb:
            yield smb
        return
    source.local_roots.check(config.root)
    covering = roots_policy.covering(config.root, source.local_roots.allows)
    if covering is None:  # never once ``check`` passed: the root itself is allowed
        raise RootUnavailable
    # The only place that knows the local backend (``test_seam.py``).
    from brain.connectors.files import local_backend

    async with local_backend.open_local(config.root, roots_policy.depth(covering)) as backend:
        yield backend
