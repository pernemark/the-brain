"""The local directory backend (Linux; ``docs/work/M04-6.md`` criteria 3 and 4).

The stand-in for a file share in section 3 of the spec: a directory of the platform's own
filesystem. It keeps no handle between calls: the root is opened again by every call, and every
blocking step runs in a worker thread (``asyncio.to_thread``) that closes each descriptor it opened
in ``finally``, also when the awaiting task is cancelled.

Opening the share checks that the root's parent is canonical (``os.path.realpath`` of it is
itself, so no symbolic link leads to the root; config error otherwise); the root's own last
component is opened with ``O_NOFOLLOW``, so a root that is, or was replaced by, a symbolic link is
"root unavailable". ``now_ns`` is the platform clock, which also sets ``ctime`` on a local
filesystem; the clock margin covers the kernel's coarse timestamps.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

from brain.connectors.files import local_fs, local_read
from brain.connectors.files.backend import BackendFailure, Entry, FileRead
from brain.connectors.files.errors import ConfigError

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
    def __init__(self, root: str) -> None:
        self._root = root

    @property
    def clock_margin_ns(self) -> int:
        return CLOCK_MARGIN_NS

    async def now_ns(self) -> int:
        return time.time_ns()

    async def list_directory(self, path: tuple[str, ...]) -> tuple[Entry, ...]:
        return await _in_thread(local_fs.list_directory, self._root, tuple(path))

    async def read_file(self, path: tuple[str, ...], file_id: int, max_bytes: int) -> FileRead:
        return await _in_thread(local_read.read_file, self._root, tuple(path), file_id, max_bytes)


def parent_canonical(root: str) -> bool:
    parent = os.path.dirname(root)
    return os.path.realpath(parent) == parent


@asynccontextmanager
async def open_local(root: str) -> AsyncIterator[LocalBackend]:
    if not await asyncio.to_thread(parent_canonical, root):
        raise ConfigError
    yield LocalBackend(root)
