"""The content store of ``read``, one client per process (``docs/work/M10-4.md`` decisions 7, 8).

The app's lifespan opens it from the settings; building the app makes none, so it reads no secret.
When it cannot be built (a missing credential file), one line with the class name is logged, and
``read`` is unavailable until a restart. Everything else of the app works. The client keeps nothing
open that must be closed: at shutdown it is dropped.

The route gets a :class:`ReadOnlyStore`: it can get a blob and do nothing else. It decodes stored
documents through :class:`OneDocument`, one at a time.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, Final

from brain.config import Settings
from brain.core.s3_content_store import S3ContentStore
from brain.extraction.records import Blobs
from brain.extraction.slices import off_loop

READS_MAX: Final = 2
"""Reads of one process that hold a connection and load content at once."""
MAX_READ_BYTES: Final = 4 * 1024 * 1024
"""The largest source or result blob that a read loads."""

_log = logging.getLogger("brain.api.read_store")


class _Places:
    """At most ``places`` pieces of thread work at once. A thread cannot be stopped, so a run that
    leaves (its client went away, or its hold bound passed) leaves the work behind; that keeps its
    place until it has ended. Waiting for a place is on the event loop."""

    def __init__(self, places: int) -> None:
        self._free = asyncio.Semaphore(places)

    async def run[Made](self, begin: Callable[[], Awaitable[Made]]) -> Made:
        await self._free.acquire()
        working = asyncio.ensure_future(begin())
        working.add_done_callback(self._ended)
        return await asyncio.shield(working)

    def _ended(self, working: asyncio.Future[Any]) -> None:
        self._free.release()
        if not working.cancelled():
            working.exception()  # seen: a run that has left does not wait for it


class OneDocument:
    """``off_loop`` for one stored document at a time: decoded, a document needs up to about fifty
    times the bytes it is stored in, so two at once could end the process."""

    def __init__(self) -> None:
        self._places = _Places(1)

    async def work(self, function: Callable[[Any], Any], value: Any) -> Any:
        return await self._places.run(lambda: off_loop(function, value))


class ReadOnlyStore:
    """``get`` of ``store``, at most :data:`READS_MAX` at once, those left behind included: a store
    that hangs costs the process that many threads and no more."""

    def __init__(self, store: Blobs) -> None:
        self._store = store
        self._places = _Places(READS_MAX)

    def __repr__(self) -> str:
        return "<ReadOnlyStore>"

    async def get(self, key: str, /) -> bytes:
        return await self._places.run(lambda: self._store.get(key))


def _no_ledger() -> Any:
    raise RuntimeError("read writes nothing")


class StoreSlot:
    """The store of one app. A ``given`` one is used as it is; without it, :meth:`lifespan` opens
    one, and there is none before and after it."""

    def __init__(self, settings: Settings, given: Blobs | None) -> None:
        self._settings = settings
        self._given = given is not None
        self._store = None if given is None else ReadOnlyStore(given)

    def __repr__(self) -> str:
        return "<StoreSlot>"

    def current(self) -> ReadOnlyStore | None:
        return self._store

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        if self._given:
            yield
            return
        try:
            self._store = ReadOnlyStore(S3ContentStore(self._settings, _no_ledger))
        except Exception as exc:
            # The class name only: the text can hold a path of the deployment.
            _log.error("content store unavailable", extra={"fields": {"error": type(exc).__name__}})
        try:
            yield
        finally:
            self._store = None
