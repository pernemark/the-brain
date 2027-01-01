"""The local directory backend (Linux; ``docs/work/M04-6.md`` criteria 3 and 4).

The stand-in for a file share in section 3 of the spec: a directory of the platform's own
filesystem. The caller (``backend.open_backend``) has already checked the root against the
operator's local roots (``source.local_roots``, ``docs/work/M04-10.md`` decision 2) before this
module makes any call. Opening the share (once per contract call) checks that the root's parent is
canonical (``os.path.realpath`` of it is itself; config error otherwise) and then opens the root
one component at a time from ``/`` with ``O_NOFOLLOW`` (``local_fs.open_root``): a symbolic link
on the root's path, also one swapped in above the root after the check, is never followed, and
the root is "root unavailable". So is a root with a mount point between the covering allowed root
and itself (``local_volume``, decision 3), checked on the descriptors just opened, before anything
is listed. Every listing and read of the call works from that one descriptor, never from the path
again, so a directory above the root exchanged during the call changes nothing it sees. The
descriptors of ``/`` and every directory above the root stay open with it, so ``access`` reads
those nodes from the very chain the call opened. They are closed when the call leaves the backend
(also on error and cancellation). Every blocking step runs in a worker thread
(``asyncio.to_thread``) that closes each descriptor it opened in ``finally``. ``now_ns`` is the
platform clock, which also sets ``ctime`` on a local filesystem; the clock margin covers the
kernel's coarse timestamps.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from brain.connectors.files import (
    local_access,
    local_fs,
    local_listing,
    local_read,
    local_volume,
)
from brain.connectors.files.backend import BackendFailure, Entry, FileRead, ItemAccess
from brain.connectors.files.errors import ConfigError, RootUnavailable

CLOCK_MARGIN_NS = 2_000_000_000


async def _in_thread[R](call: Callable[..., R], *args: object) -> R:
    """``call(*args)`` in a worker thread; an ``OSError`` that escaped a step (none should: each
    system call converts its own) becomes :class:`BackendFailure`, with no context."""
    try:
        return await asyncio.to_thread(call, *args)
    except OSError:
        pass
    raise BackendFailure


class LocalBackend:
    def __init__(self, root: local_fs.Root | None) -> None:
        self._root = root  # None: the root could not be opened, every step fails

    def _opened(self) -> local_fs.Root:
        if self._root is None:
            raise BackendFailure
        return self._root

    @property
    def clock_margin_ns(self) -> int:
        return CLOCK_MARGIN_NS

    @property
    def group_confirms(self) -> bool:
        return False  # a group is nothing here: ``access`` says for itself (``local_access``)

    async def now_ns(self) -> int:
        return time.time_ns()

    async def list_directory(self, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return await _in_thread(local_listing.list_directory, self._opened(), tuple(path))

    async def read_file(self, path: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
        root = self._opened()
        return await _in_thread(local_read.read_file, root, tuple(path), file_id, max_bytes)

    async def access(self, path: tuple[str, ...], file_id: int) -> ItemAccess:
        root = self._opened()
        return await _in_thread(local_access.access, root, tuple(path), file_id)

    async def root_access(self) -> ItemAccess:
        return await _in_thread(local_access.root_access, self._opened())

    async def stat_path(self, path: tuple[str, ...]) -> Entry:
        return await _in_thread(local_read.stat_entry, self._opened(), tuple(path))

    async def begin_group(self) -> None:
        """Nothing: every call reads and re-checks its own directories."""

    async def end_group(self, confirm: bool = True) -> bool:
        return True


def parent_canonical(root: str) -> bool:
    parent = os.path.dirname(root)
    return os.path.realpath(parent) == parent


def _close_opened(opening: asyncio.Future[local_fs.Root]) -> None:
    if not opening.cancelled() and opening.exception() is None:
        local_fs.close_root(opening.result())


async def _open_root(root: str, covering_depth: int) -> local_fs.Root | None:
    """The root opened and its mounts checked in a worker thread; if the caller is cancelled
    meanwhile, the descriptor is closed when the thread finishes. None if it cannot be opened or
    a mount lies below the covering allowed root."""
    opening = asyncio.ensure_future(
        asyncio.to_thread(local_volume.open_within, root, covering_depth)
    )
    try:
        return await asyncio.shield(opening)
    except asyncio.CancelledError:
        opening.add_done_callback(_close_opened)
        raise
    except BackendFailure:
        return None


@asynccontextmanager
async def open_local(root: str, covering_depth: int) -> AsyncIterator[LocalBackend]:
    """The local backend of ``root``, which the operator's list allows through its covering
    allowed root of ``covering_depth`` components (``roots_policy``; checked by the caller before
    this is called)."""
    canonical: bool | None = None
    try:
        canonical = await _in_thread(parent_canonical, root)
    except BackendFailure:
        canonical = None  # realpath failed, e.g. while the path was changing
    if canonical is None:
        raise RootUnavailable
    if not canonical:
        raise ConfigError("root")
    opened = await _open_root(root, covering_depth)
    try:
        yield LocalBackend(opened)
    finally:
        if opened is not None:
            local_fs.close_root(opened)
