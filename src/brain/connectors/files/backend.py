"""The backend seam of the file-share connector (``docs/work/M04-6.md`` criterion 3, D7).

A backend lists directories and reads regular files of one share, addressed from the share's root
by the raw names it listed. The connector depends only on what is defined here; the local
directory backend (``local_backend``) is the first implementation and the SMB backend (M04-10) the
second. ``tests/connectors/files/backend_conformance.py`` holds the properties every backend
keeps:

- it never follows a symbolic link or reparse point and never resolves a name outside the root;
- it never opens anything but a regular file for reading;
- it verifies ``file_id`` and volume on the opened handle, and refuses a link count other than 1;
- it reads at most ``max_bytes + 1`` bytes and reports a file changed or moved during the read;
- it releases every handle before a call returns, also on error and cancellation.

Errors are the classes below. They carry no text and no arguments; the connector maps them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Literal, Protocol

from brain.connectors.files import config_policy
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


class ShareBackend(Protocol):
    @property
    def clock_margin_ns(self) -> int:
        """How far the backend's clock may lag the clock that sets ``ctime`` (nanoseconds)."""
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


@asynccontextmanager
async def open_backend(source: Source) -> AsyncIterator[ShareBackend]:
    """The backend ``source.config["backend"]`` names, released on exit (also on error and
    cancellation). Raises the connector's config error for a configuration it refuses."""
    config = config_policy.parse(source.config)
    # The only place that knows the local backend (``test_seam.py``).
    from brain.connectors.files import local_backend

    async with local_backend.open_local(config.root) as backend:
        yield backend
