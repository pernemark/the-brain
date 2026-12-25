"""The content store of ``read``, one client per process (``docs/work/M10-4.md`` decisions 7, 8).

The app's lifespan opens it from the settings; building the app makes none, so it reads no secret.
When it cannot be built (a missing credential file), one line with the class name is logged, and
``read`` is unavailable until a restart. Everything else of the app works. The client keeps nothing
open that must be closed: at shutdown it is dropped.

The route gets a :class:`ReadOnlyStore`: it can get a blob and do nothing else. What it gets is
decoded and cut by :class:`DecodeThread`, one blob at a time.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Any, Final

from brain.config import Settings
from brain.core.s3_content_store import S3ContentStore
from brain.extraction.records import Blobs

READS_MAX: Final = 2
"""Reads of one process that hold a connection and load content at once."""
MAX_RESULT_BYTES: Final = 2 * 1024 * 1024
"""The largest stored result of an extraction that a read loads whole: one over 1 MiB only when it
has no parts (``docs/work/M10-15.md``), whose cost is far lower. Decoding the dearest one found
needs 33 times as much memory, 36 after several reads, and a damaged one 53. Reads at both bounds
took at most 94 MiB over the idle process. The container reserves 128 MiB for reads, and a bound is
chosen to stay under 96, which leaves a margin for a dearer shape (``docs/work/M10-14.md``): raise
neither without a new measurement."""
MAX_SOURCE_BYTES: Final = 1024 * 1024
"""The largest source text that a read loads. It never becomes a document: cutting lines from the
dearest one found needs 10 times as much memory."""

_log = logging.getLogger("brain.api.read_store")


class DecodeThread:
    """``off_loop`` on one thread of its own, for one blob at a time.

    Decoded, a blob needs many times the bytes it is stored in, so two at once could end the
    process. The thread is always the same one because each thread keeps some of the memory it has
    freed: on the threads of the pool the process would grow from read to read.

    Waiting for a turn is on the event loop. A read that leaves before its turn gives it up; one
    that leaves during it cannot stop the thread, so the next one waits until that has ended."""

    def __init__(self) -> None:
        self._thread = ThreadPoolExecutor(1, "read-decode")

    async def work(self, function: Callable[[Any], Any], value: Any) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self._thread, function, value)


class ReadOnlyStore:
    """``get`` of ``store``, at most :data:`READS_MAX` at once.

    The client is blocking, so a run that ends at its hold bound leaves a request behind that still
    holds a thread and the bytes that come. It keeps its place here until it has ended: a store
    that hangs costs the process that many threads and no more."""

    def __init__(self, store: Blobs) -> None:
        self._store = store
        self._places = asyncio.Semaphore(READS_MAX)

    def __repr__(self) -> str:
        return "<ReadOnlyStore>"

    async def get(self, key: str, /) -> bytes:
        await self._places.acquire()
        request = asyncio.ensure_future(self._store.get(key))
        request.add_done_callback(self._ended)
        return await asyncio.shield(request)

    def _ended(self, request: asyncio.Future[bytes]) -> None:
        self._places.release()
        if not request.cancelled():
            request.exception()  # seen: a run that has left does not wait for it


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
