"""Stopping the SMB backend's blocking threads (``docs/work/M04-20.md`` decision 5).

A contract call blocks in a worker thread, which nothing can interrupt but its socket ending.
:class:`Opening` lets the event loop end the connect that such a thread is in, and every one it
would try after it; :func:`settle` waits for the thread, however often the waiting task is
cancelled meanwhile.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Protocol


class Abortable(Protocol):
    def abort(self) -> None: ...


class Opening:
    """The connect of one contract call, over one connection for each address in turn."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stopped = False
        self._current: Abortable | None = None

    def attach(self, connection: Abortable) -> None:
        """``connection`` is the next to be opened; if the call has stopped it is aborted first,
        so it never opens a socket."""
        with self._lock:
            self._current = connection
            stopped = self._stopped
        if stopped:
            connection.abort()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            current = self._current
        if current is not None:
            current.abort()


async def settle(running: asyncio.Future[Any]) -> None:
    """Return when ``running`` is done. For a task that is already cancelled: a further
    cancellation does not end the wait, and the caller raises its own when this returns."""
    while not running.done():
        try:
            await asyncio.wait([running])
        except asyncio.CancelledError:
            continue
