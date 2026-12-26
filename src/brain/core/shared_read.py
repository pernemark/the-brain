"""One read for everybody who was waiting for it before it began (``docs/work/M12-103.md``
decision 1).

Whoever asks joins the read that has not begun yet; if none is waiting, he is the first of a new
one. The group is closed when the read has its turn, on the event loop and before its thread starts:
who asks after that is in the next one. So

- nobody gets what was read before he asked, and no result is kept for later;
- however many ask, at most two reads are left to do: the one under way, and the next.

Each read belongs to a task of its own and not to its first caller, who may leave like any other:
when nobody waits any more it is still done, once. This module waits without a limit. The caller
says how long he wants to wait, and what he leaves takes nothing from the others.

An error of the read, or of the start of its thread, is told to everybody in the group as
:class:`ReadFailed`, made anew for each: the exception itself is given to nobody, since its text and
its frames may hold what was read. The object keeps no result either: the task ends with none, and
only those who wait hold the group's answer.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from brain.core.single_thread import SingleThread


class ReadFailed(Exception):
    """The read raised, or its thread could not be started. Fixed text; ``error`` is the class name
    of what was raised, and nothing else of it is told."""

    def __init__(self, error: str) -> None:
        super().__init__("the read failed")
        self.error = error


class SharedRead[T]:
    """Shares the runs of ``work`` in ``thread``. Building it reads nothing."""

    def __init__(self, thread: SingleThread, work: Callable[[], T]) -> None:
        self._thread = thread
        self._work = work
        # The answer of the read that has not begun: what it gave, or the class name of its error.
        self._open: asyncio.Future[tuple[T] | str] | None = None
        self._tasks: set[asyncio.Task[None]] = set()  # the event loop keeps only weak references

    def __repr__(self) -> str:
        return f"<SharedRead {self._thread!r}>"

    async def read(self) -> T:
        """What a read gave that began after this call; :class:`ReadFailed` when it gave nothing."""
        if self._open is None:
            self._open = self._begin()
        found = await asyncio.shield(self._open)  # a caller who leaves does not end it for others
        if isinstance(found, str):
            raise ReadFailed(found)
        return found[0]

    def _begin(self) -> asyncio.Future[tuple[T] | str]:
        answer: asyncio.Future[tuple[T] | str] = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self._run(answer))

        def ended(task: asyncio.Task[None]) -> None:
            self._tasks.discard(task)
            if not answer.done():  # cancelled, at whatever point: the process is ending
                self._close(answer)
                answer.set_result(asyncio.CancelledError.__name__)

        self._tasks.add(task)
        task.add_done_callback(ended)
        return answer

    def _close(self, answer: asyncio.Future[tuple[T] | str]) -> None:
        """Nobody joins the group of ``answer`` any more."""
        if self._open is answer:
            self._open = None

    async def _run(self, answer: asyncio.Future[tuple[T] | str]) -> None:
        found: tuple[T] | str
        try:
            found = (await self._thread.run(self._work, lambda: self._close(answer)),)
        except Exception as error:
            found = type(error).__name__
        answer.set_result(found)
