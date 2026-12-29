"""The part of the console's process that carries requests out, one at a time
(``docs/work/M13-29.md`` decisions 3 and 5). Taking, leasing, the looks before anything is done and
how a request ends are the core's loop (``brain.core.operator_request_loop``); this gives it who
acts and what is done.

**Who acts** is the one who confirmed the request, or the one who asked when nobody had to. That
name comes from the row, so this module alone asks for an operator without a token
(``OperatorReads.stored_operator``), and it is looked at again: that it is listed and enabled
before anything is done and each minute (``may_act``), and in each transaction of a step (phase two
of the operator check). The loop's own transactions touch the requests alone and need no operator,
so the end of a request can be written when its operator was disabled.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from fastapi import HTTPException

from brain.core.operator_request_loop import RequestLoop
from brain.core.operator_request_steps_policy import DONE, INVALID, NOT_ALLOWED, Steps
from brain.core.operator_requests import Request
from brain.core.own_task import END_SECONDS
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.request_steps import RequestSteps
from brain.operations.request_steps_policy import PERFORMER, NotBegun

_log: Final = logging.getLogger("brain.operations.requests")


class RequestPerformer:
    """Built once per app. Its loop runs from :meth:`start` to :meth:`ended`."""

    def __init__(
        self,
        reads: OperatorReads,
        steps: RequestSteps,
        *,
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._reads = reads
        self._steps = steps
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._loop = RequestLoop(
            PERFORMER,
            connect=reads.connections,
            carry_out=self._carry_out,
            may_act=reads.may_act,
            stop=self._stop,
            sleep=sleep,
            clock=clock,
        )

    def __repr__(self) -> str:
        return "<RequestPerformer>"

    def wake(self) -> None:
        """There may be a request: look now."""
        self._loop.wake()
        self._steps.wake()

    def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._loop.run())

    async def ended(self) -> None:
        """Stop, and wait until the request that is at work has its end written, for as long as
        ``OwnTasks.ended`` waits: both share the second that the console's process has for it. What
        takes longer leaves the request ``running``, and it is ``lost`` when its lease is over."""
        self._stop.set()
        if self._task is not None:
            await asyncio.wait({self._task}, timeout=END_SECONDS)
            self._task.cancel()

    async def _carry_out(self, request: Request, steps: Steps) -> str | None:
        """The steps in their order, until one is not done. ``at_work`` is true only from when a
        step begins until the next one is looked at: one that is stopped before it began, while it
        waits for the place among others, is ``not_started``. Nothing begins for a request with a
        step that this process does not carry out."""
        steps.at_work = False  # the loop says so of the whole request
        if any(step["action"] not in self._steps.actions for step in request.steps):
            return INVALID  # of a version that carries out more
        try:
            operator = self._reads.stored_operator(request.decided_by or request.asked_by)
        except HTTPException:
            return NOT_ALLOWED
        for step in request.steps:
            code = await self._step(operator, request, step, steps)
            if code is not None:
                return code
        return None

    async def _step(
        self, operator: Operator, request: Request, step: dict[str, Any], steps: Steps
    ) -> str | None:
        steps.at_work = False
        action = step["action"]
        do = self._steps.actions[action]

        def begun() -> None:
            steps.at_work = True
            fields = {
                "event": "step",
                "number": request.number,
                "actions": [action],
                "source_id": request.source_id and str(request.source_id),
                "channel": request.channel,
                "operator": operator.name,
            }
            _log.info("operator request", extra={"fields": fields})

        try:
            found = await do(operator, request, step, begun)
        except NotBegun as refused:
            return refused.code
        steps(found.outcome, found.code, found.report)
        return None if found.outcome == DONE else found.code
