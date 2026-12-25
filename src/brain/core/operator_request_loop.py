"""How a process carries out the requests of an operator: one loop for every performer
(``docs/work/M13-21.md`` decision 1; the outcomes are those of "The contract" in
``docs/work/M13-18.md``).

It takes one request, looks at it again, keeps its lease while ``carry_out`` works, and writes how
it ended. It carries nothing out itself: whoever builds it gives ``carry_out`` and ``may_act``.

- **Only what** ``take`` **gave is carried out,** once its commit is known. A commit without an
  answer is no request: nothing is done, and the row is ``lost`` when its lease is over.
- **Before anything is done** it works out again whether a person had to confirm the request, and
  asks ``may_act`` for the one in whose name it is done. No answer is no.
- **The lease** is counted from before the call that gave it, so it ends here before it ends in the
  database. Each minute one transaction asks ``may_act`` again and extends it, only after a yes. A
  clear no, or a refusal to extend, cancels the work at once. Without an answer it is tried again
  until the lease is over, and that cancels the work too: so nothing goes on for longer than a
  lease after the last yes. Nothing else is taken until the work has ended.
- **One connection at a time:** a transaction waits until the last one has let go of its own.
- **A stop** cancels the work. The end of the request is still written, for as long as the process
  waits for :meth:`RequestLoop.run`.
- No record holds a step, a result, the text of an error or a name: numbers, known actions and
  codes alone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Final

import psycopg

from brain.core.bounded_waits import Waits
from brain.core.db import DatabaseUnavailable
from brain.core.engine_reasons import reason_of
from brain.core.operator_request_policy import ACTIONS
from brain.core.operator_request_steps_policy import (
    ERROR,
    NOT_ALLOWED,
    STOPPED,
    UNAVAILABLE,
    Report,
    Steps,
    actions_of,
    is_code,
    refusal_of,
    stored_form,
)
from brain.core.operator_requests import OperatorRequestError, Request, extend, fail, finish, take

logger = logging.getLogger(__name__)

EVERY_SECONDS: Final = 30.0
"""How long it rests when there is no request, and after an error."""
LEASE_SECONDS: Final = 300.0  # what ``operator_requests`` gives
EXTEND_SECONDS: Final = 60.0
RETRY_SECONDS: Final = 5.0
TRY_SECONDS: Final = 30.0
"""How long one transaction of the loop may take."""

Conn = psycopg.AsyncConnection[Any]
Connect = Callable[[], AbstractAsyncContextManager[Conn]]
"""A connection for one transaction."""
MayAct = Callable[[Conn, str], Awaitable[bool]]
"""Whether this name may have something done now. It raises when that could not be looked at."""
CarryOut = Callable[[Request, Steps], Awaitable[str | None]]
"""Does the steps in order, says how each ended, and gives None when all are done, else the fixed
code that the request ends with. **It says that a step is** ``done`` **only once the step's own work
is committed,** so that this is true whatever follows. What it raises becomes ``unavailable`` or
``error``. When it is cancelled it ends what it does, and nothing of it goes on afterwards."""


@dataclass
class _Lease:
    until: float


class RequestLoop:
    """The loop of a process for one performer. ``stop`` ends it. The clock never jumps."""

    def __init__(
        self,
        performer: str,
        *,
        connect: Connect,
        carry_out: CarryOut,
        may_act: MayAct,
        stop: asyncio.Event,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._performer = performer
        self._connect = connect
        self._carry_out = carry_out
        self._may_act = may_act
        self._stop = stop
        self._sleep = sleep
        self._clock = clock
        self._woken = asyncio.Event()
        self._waits = Waits(sleep)
        self._one = asyncio.Lock()  # held by whatever has the connection

    def __repr__(self) -> str:
        return f"<RequestLoop {self._performer}>"

    def wake(self) -> None:
        """There may be a request: look now."""
        self._woken.set()

    async def run(self) -> None:
        """Until ``stop`` is set. An error is logged by its class, and does not end it."""
        while not self._stop.is_set():
            self._woken.clear()
            try:
                more = await self._next()
            except Exception as error:
                self._failed("take", error)
                more = False
            if not more:
                await self._waits.first(
                    self._stop.wait(), self._woken.wait(), self._sleep(EVERY_SECONDS)
                )

    # --- one request ------------------------------------------------------------------------------

    async def _next(self) -> bool:
        """Take one request and carry it out. False: there was none."""
        sent = self._clock()
        request = await self._transaction(lambda conn: take(conn, self._performer))
        if request is None:
            return False
        self._record("started", request, None)
        lease = _Lease(sent + LEASE_SECONDS)
        steps = Steps(request)
        code = await self._carried(request, steps, lease)
        code, result = stored_form(steps, code)
        written = await self._end(request.number, code, result, lease)
        self._record("ended" if written else "lost", request, code)
        return True

    async def _carried(self, request: Request, steps: Steps, lease: _Lease) -> str | None:
        """Carry it out while the lease is kept; the code that it ends with."""
        if self._stop.is_set():
            steps.close(STOPPED, None)
            return STOPPED
        work = asyncio.create_task(self._work(request, steps))
        keep = asyncio.create_task(self._keep(request, lease))
        stop = asyncio.create_task(self._stop.wait())
        try:
            await asyncio.wait({work, keep, stop}, return_when=asyncio.FIRST_COMPLETED)
            cancelled = None
            if not work.done():
                cancelled = keep.result() if keep.done() and not keep.exception() else STOPPED
            while not work.done():
                work.cancel()  # again only after a while: a second one can cut its cleaning up
                await self._waits.first(asyncio.wait({work}), self._sleep(TRY_SECONDS))
        finally:
            self._waits.drop(work, keep, stop)
        code, report = self._ended(work, cancelled)
        steps.close(code, report)
        return code

    async def _work(self, request: Request, steps: Steps) -> str | None:
        """Both looks, then the steps."""
        if (refusal := refusal_of(request)) is not None:
            return refusal
        try:
            allowed = await self._transaction(lambda conn: self._allowed(conn, request))
        except Exception as error:
            self._failed("look", error)
            return UNAVAILABLE
        if not allowed:
            return NOT_ALLOWED
        steps.at_work = True
        code = await self._carry_out(request, steps)
        if not (steps.complete if code is None else is_code(code)):
            raise OperatorRequestError("a request does not end like this")
        steps.at_work = False
        return code

    async def _allowed(self, conn: Conn, request: Request) -> bool:
        """Whether the one in whose name it is done may have it done now."""
        name = request.decided_by or request.asked_by  # whoever confirmed it acts
        return await self._may_act(conn, name) is True

    def _ended(
        self, work: asyncio.Task[str | None], cancelled: str | None
    ) -> tuple[str | None, Report | None]:
        """The code of work that has ended, and what is said of the step that it was at.
        ``cancelled``: why it was cancelled, if it was."""
        error = asyncio.CancelledError() if work.cancelled() else work.exception()
        if error is None:
            return work.result(), None  # also when it was done before the cancellation reached it
        if cancelled is not None:
            return cancelled, None
        self._failed("work", error)
        if isinstance(error, psycopg.Error | DatabaseUnavailable):
            return UNAVAILABLE, None
        return ERROR, {"error_class": reason_of(error)}

    async def _keep(self, request: Request, lease: _Lease) -> str:
        """Extend the lease each minute, for one who may still act. When nothing extends it any
        more: the code that the work ends with."""

        async def refusal(conn: Conn) -> str | None:
            if not await self._allowed(conn, request):
                return NOT_ALLOWED
            return None if await extend(conn, request.number, self._performer) else STOPPED

        pause = EXTEND_SECONDS
        while (left := lease.until - self._clock()) > 0:
            await self._sleep(min(pause, left))
            sent = self._clock()
            if sent >= lease.until:
                break
            try:
                refused = await self._transaction(refusal, lease.until - sent)
            except Exception as error:
                self._failed("extend", error)
                pause = RETRY_SECONDS
                continue
            if refused is not None:
                return refused
            lease.until = sent + LEASE_SECONDS
            pause = EXTEND_SECONDS
        return UNAVAILABLE

    async def _end(self, number: int, code: str | None, result: Report, lease: _Lease) -> bool:
        """Write how it ended, once at least and again until the lease is over. False: it was never
        written, so the request is lost."""

        async def write(conn: Conn) -> bool:
            if code is None:
                return await finish(conn, number, self._performer, result)
            return await fail(conn, number, self._performer, code, result)

        while True:
            try:
                await self._transaction(write)
                return True  # False there: an earlier try had written it, without an answer
            except OperatorRequestError as error:  # the database does not take a report
                self._failed("end", error)
                if not any(step["report"] for step in result["steps"]):
                    return False
                code = ERROR
                result = {"steps": [{**step, "report": None} for step in result["steps"]]}
                continue
            except Exception as error:
                self._failed("end", error)
            if self._clock() + RETRY_SECONDS >= lease.until:
                return False
            await self._sleep(RETRY_SECONDS)

    async def _transaction[T](
        self, work: Callable[[Conn], Awaitable[T]], seconds: float = TRY_SECONDS
    ) -> T:
        """What ``work`` gives, once its transaction is known to be committed. ``TimeoutError``
        after ``seconds``, and after :data:`TRY_SECONDS` at most: it may be committed or not."""

        async def transaction() -> T:
            async with self._one, self._connect() as conn, conn.transaction():
                found = await work(conn)
            return found

        return await self._waits.within(min(seconds, TRY_SECONDS), transaction())

    # --- records ----------------------------------------------------------------------------------

    def _record(self, event: str, request: Request, code: str | None) -> None:
        fields = {
            "event": event,
            "number": request.number,
            "actions": [action for action in actions_of(request) if action in ACTIONS],
            "source_id": request.source_id and str(request.source_id),
            "channel": request.channel,
            "performer": self._performer,
            "code": code,
        }
        logger.info("operator request", extra={"fields": fields})

    def _failed(self, step: str, error: BaseException) -> None:
        fields = {"performer": self._performer, "step": step, "error_type": reason_of(error)}
        logger.warning("operator request loop", extra={"fields": fields})
