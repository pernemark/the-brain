"""Blocking file work off the event loop, one thread at a time (``docs/work/M13-6.md`` decision 14,
``docs/work/M13-7.md`` decision 7).

A file operation on a dead mount can block its thread for ever, and nothing can stop it. So:

- there is at most one thread at a time, started for one operation and gone after it. While one
  hangs, later calls wait for it on the event loop, not in a queue of a thread pool, and one that
  gives up while it waits leaves nothing behind;
- the thread is a daemon of its own, not one of the event loop's default pool: other work never
  waits behind it, it never waits behind other work, and nothing joins it at the end.

This module waits without a limit. The caller says how long it wants to wait.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from contextlib import suppress


def _nothing() -> None:
    pass


class SingleThread:
    """Runs one piece of work at a time, each in a new daemon thread named ``name``."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._slot = asyncio.Semaphore(1)

    def __repr__(self) -> str:
        return f"<SingleThread {self._name}>"

    async def run[T](self, work: Callable[[], T], begun: Callable[[], None] = _nothing) -> T:
        """What ``work`` gives or raises. The slot is held until the thread ends, also when the
        caller has given up. ``begun`` is called once the slot is held, just before the thread
        starts."""
        await self._slot.acquire()
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[T] = loop.create_future()

        def finish(result: tuple[T] | None, error: BaseException | None) -> None:
            self._slot.release()
            if answer.done():
                return
            if result is not None:
                answer.set_result(result[0])
            else:
                answer.set_exception(error or RuntimeError())

        def run() -> None:
            result, error = None, None
            try:
                result = (work(),)
            except Exception as exc:
                error = exc.with_traceback(None)  # its frames may hold a secret
            finally:
                with suppress(RuntimeError):  # the loop is closed: the process is ending
                    loop.call_soon_threadsafe(finish, result, error)

        try:
            begun()
            threading.Thread(target=run, name=self._name, daemon=True).start()
        except BaseException:
            self._slot.release()
            raise
        return await answer
