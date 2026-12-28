"""The one place for a connection test in the console's process (``docs/work/M13-29.md`` decision
4): the page's button and the requests over MCP share it, so no two connectors are at work.

- **A test that nobody confirmed gives way.** When a person comes, the test of a request is
  cancelled, and the person's begins once that one has ended, within the time of the page's
  request. The same when a person has confirmed another request, which is asked when it begins, at
  each :meth:`Place.look` and every :data:`LOOK_SECONDS` (``docs/work/M13-18.md`` decision 7).
- **A person's test gives way to nobody,** nor does one that a person confirmed. A
  request waits for the place up to :data:`WAIT_SECONDS`; a second person is refused at once.
- **The place is free when the work has ended,** not when it was cancelled: a connector that does
  not stop keeps it.

``threads`` read the credentials for every test of the app, so a directory that hangs holds one of
them and not one for each test.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, Final

from brain.core.bounded_waits import Waits
from brain.core.secret_ahead import SecretThreads

WAIT_SECONDS: Final = 300.0
"""How long a request waits for a person's test."""
LOOK_SECONDS: Final = 60.0
"""How often a test that nobody confirmed asks whether a confirmed one waits: another process can
have confirmed it, which wakes nobody here."""
AGAIN_SECONDS: Final = 10.0
"""How long cancelled work has to end before it is cancelled again: a second one can cut its
cleaning up."""

Work = Callable[[], Coroutine[Any, Any, Any]]
Look = Callable[[], Awaitable[bool]]
"""Whether a request that a person confirmed waits. It raises nothing."""


class PlaceTaken(Exception):
    """A person has the place, or waits for it. Fixed text."""


class Busy(Exception):
    """A person had the place for all of the time that a request waits. Fixed text."""


class GaveWay(Exception):
    """A person wanted the place, or confirmed a request: the work of this one was cancelled and has
    ended, whatever it gives, or had not begun. Fixed text."""


class Place:
    """Built once per app. Holds the work that has the place."""

    def __init__(self, sleep: Callable[[float], Awaitable[object]] = asyncio.sleep) -> None:
        self.threads = SecretThreads()
        self._sleep = sleep
        self._waits = Waits(sleep)
        self._person = False  # one has the place, or waits for it
        self._work: asyncio.Task[Any] | None = None
        self._wanted = asyncio.Event()  # a person waits for the work of a request to end
        self._news = asyncio.Event()
        self._look = asyncio.Event()

    def __repr__(self) -> str:
        return "<Place>"

    def look(self) -> None:
        """A request may have been confirmed: whoever gives way to one asks now."""
        self._look.set()

    def _tell(self) -> None:
        """Wake whoever waits for the place. Each looks at it again."""
        news, self._news = self._news, asyncio.Event()
        news.set()

    def _begin(self, work: Work, *, person: bool) -> asyncio.Task[Any]:
        task = self._work = asyncio.create_task(work())

        def ended(task: asyncio.Task[Any]) -> None:
            self._work = None
            if person:
                self._person = False
            if not task.cancelled():
                task.exception()  # seen: the event loop does not log it, with a connector's text
            self._tell()

        task.add_done_callback(ended)
        return task

    async def for_person(self, work: Work, until: float) -> Any:
        """What ``work`` gives, by ``until`` on the event loop's clock. :class:`PlaceTaken` when
        another person is there. ``TimeoutError`` when it is too late: work that had begun is
        cancelled, and keeps the place until it has ended."""
        if self._person:
            raise PlaceTaken("a connection test is under way")
        self._person = True
        loop = asyncio.get_running_loop()
        try:
            while self._work is not None:
                self._wanted.set()
                async with asyncio.timeout_at(until):
                    await self._news.wait()
        except BaseException:
            self._person = False
            self._wanted.clear()
            self._tell()
            raise
        self._wanted.clear()
        task = self._begin(work, person=True)
        try:
            await asyncio.wait({task}, timeout=max(0.0, until - loop.time()))
        finally:
            if not task.done():
                task.cancel()
        if not task.done() or task.cancelled():
            raise TimeoutError
        return task.result()

    async def for_confirmed(self, work: Work) -> Any:
        """What ``work`` of a request that a person confirmed gives: it is a person's test, which
        waits. :class:`Busy` and a cancellation are as :meth:`for_request` has them."""
        await self._free()
        self._person = True
        task = self._begin(work, person=True)
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            await self._over(task)
            raise
        return task.result()

    async def for_request(self, work: Work, confirmed: Look | None = None) -> Any:
        """What ``work`` gives. :class:`Busy` after :data:`WAIT_SECONDS` without the place,
        :class:`GaveWay` when a person took it, or once ``confirmed`` says yes. A cancellation of
        the caller comes out of here only when ``work`` has ended."""
        if confirmed is None:
            return await self._giving_way(work, None)
        self._look.clear()
        if await confirmed():
            raise GaveWay("a person confirmed a request")
        yes = asyncio.create_task(self._until_yes(confirmed))
        try:
            return await self._giving_way(work, yes)
        finally:
            self._waits.drop(yes)

    async def _until_yes(self, confirmed: Look) -> None:
        while True:
            await self._waits.first(self._look.wait(), self._sleep(LOOK_SECONDS))
            self._look.clear()  # before the look: what comes during it is looked at after it
            if await confirmed():
                return

    async def _giving_way(self, work: Work, yes: asyncio.Task[None] | None) -> Any:
        await self._free(yes)
        self._wanted.clear()
        task = self._begin(work, person=False)
        gives_way = [self._wanted.wait()] + ([] if yes is None else [asyncio.wait({yes})])
        try:
            await self._waits.first(asyncio.wait({task}), *gives_way)
        except asyncio.CancelledError:
            await self._over(task)
            raise
        if not task.done():
            if await self._over(task):
                raise asyncio.CancelledError
            # Whatever it made of that, a report too: nobody can tell a true one from what a
            # connector says when it is cancelled.
            raise GaveWay("a person goes first")
        return task.result()

    async def _free(self, yes: asyncio.Task[None] | None = None) -> None:
        """Until nobody has the place. Nothing is awaited between that and taking it.
        :class:`GaveWay` once ``yes`` has ended."""
        if not self._person and self._work is None:
            return
        more = set() if yes is None else {yes}
        late = asyncio.ensure_future(self._sleep(WAIT_SECONDS))
        try:
            while self._person or self._work is not None:
                if late.done():
                    raise Busy("a person tests a connection")
                await self._waits.first(
                    self._news.wait(),
                    asyncio.wait({late, *more}, return_when=asyncio.FIRST_COMPLETED),
                )
                if yes is not None and yes.done():
                    raise GaveWay("a person confirmed a request")
        finally:
            self._waits.drop(late)

    async def _over(self, task: asyncio.Task[Any]) -> bool:
        """Cancel ``task`` until it has ended; whether the caller was cancelled meanwhile."""
        cancelled = False
        while not task.done():
            task.cancel()
            try:
                await self._waits.first(asyncio.wait({task}), self._sleep(AGAIN_SECONDS))
            except asyncio.CancelledError:
                cancelled = True
        return cancelled
