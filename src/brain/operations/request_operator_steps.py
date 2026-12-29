"""The steps of a confirmed request that are about a collection or an operator identity
(``docs/work/M13-25.md`` decisions 5 and 7): ``retire``, ``reinstate``, ``operator_add``,
``operator_enable`` and ``operator_disable``. Each is the command's own function, in one
transaction in the name of the one who confirmed: the operator, the source and its digest, the
lease, then the write. What the function records is written once that is committed.

A refusal of a function is the code ``invalid``, and the report of an identity step has the
function's own. **A switching off that is not known to hold is never ``done``.**
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    INVALID,
    NOT_ALLOWED,
    STOPPED,
    UNAVAILABLE,
    UNKNOWN,
)
from brain.core.operator_requests import Request, extend
from brain.operations import identity_commands, onboard_source, retire_commands
from brain.operations.command_step import Step, Stopped
from brain.operations.console_answer_calc import shown_time
from brain.operations.console_body_policy import CHANGED
from brain.operations.onboard_source import REMOVED
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_reads import locked_source
from brain.operations.request_shown_policy import locks_out
from brain.operations.request_steps_policy import PERFORMER, Outcome

_REFUSALS = frozenset({CHANGED, REMOVED, STOPPED})
Do = Callable[[Connection, Step], Awaitable[Outcome]]


class OperatorSteps:
    """Built once per app. Holds no request."""

    def __init__(self, reads: OperatorReads) -> None:
        self._reads = reads

    def __repr__(self) -> str:
        return "<OperatorSteps>"

    async def retire(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        return await self._collection(operator, request, step, begun, retire_commands.retire)

    async def reinstate(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        return await self._collection(operator, request, step, begun, retire_commands.reinstate)

    async def add(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            return await identity_commands.add(conn, step["name"], self._reads.operators, running)

        return await self._identity(operator, request, begun, write)

    async def enable(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            listed = self._reads.operators
            return await identity_commands.enable(conn, step["name"], listed, running)

        return await self._identity(operator, request, begun, write)

    async def disable(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        if locks_out(step["name"], operator.name):  # looked at when it was asked and confirmed
            begun()
            return Outcome(FAILED, INVALID)

        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            return await identity_commands.disable(conn, step["name"], running)

        return await self._identity(operator, request, begun, write)

    async def _identity(
        self,
        operator: Operator,
        request: Request,
        begun: Callable[[], None],
        write: Callable[[Connection, Step], Awaitable[Mapping[str, Any]]],
    ) -> Outcome:
        async def do(conn: Connection, running: Step) -> Outcome:
            try:
                written = await write(conn, running)
            except identity_commands.Refused as refused:  # what it ended is committed
                return Outcome(FAILED, INVALID, {"refused": refused.code})
            except identity_commands.NotEnded:
                return Outcome(UNKNOWN, UNAVAILABLE)
            report = {"changed": written["changed"], "state": written["state"]}
            return Outcome(DONE, None, report)

        return await self._carried(operator, request, begun, do)

    async def _collection(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
        write: Callable[[Connection, str, str, Step], Awaitable[Mapping[str, Any]]],
    ) -> Outcome:
        source_id = request.source_id
        assert source_id is not None  # the loop has looked: these steps are about a source

        async def do(conn: Connection, running: Step) -> Outcome:
            row, digest = await locked_source(conn, source_id)
            if digest != request.settings_digest:
                raise onboard_source.Refused(CHANGED, CHANGED)
            try:
                written = await write(conn, row.name, step["collection"], running)
            except retire_commands.Refused:
                return Outcome(FAILED, INVALID)
            except retire_commands.NotEnded:
                return Outcome(UNKNOWN, UNAVAILABLE)
            stored = written.get("retired_since")  # as every time of a request is said
            since = None if stored is None else shown_time(datetime.fromisoformat(stored))
            return Outcome(DONE, None, {"changed": written["changed"], "retired_since": since})

        return await self._carried(operator, request, begun, do)

    async def _carried(
        self, operator: Operator, request: Request, begun: Callable[[], None], do: Do
    ) -> Outcome:
        running: list[Step] = []
        begun()

        async def action(conn: Connection) -> Outcome:
            async def extended() -> None:
                if not await extend(conn, request.number, PERFORMER):
                    raise Stopped

            running.append(Step(request.number, extended))
            try:
                return await do(conn, running[-1])
            except Stopped:
                raise onboard_source.Refused(STOPPED, STOPPED) from None

        try:
            found = await self._reads.write(operator, action, self._reads.budget())
        except HTTPException as error:
            if error.status_code == 403:
                return Outcome(FAILED, NOT_ALLOWED)
            return Outcome(UNKNOWN, UNAVAILABLE)  # nobody knows whether it was committed
        if isinstance(found, onboard_source.Refused):  # rolled back
            return Outcome(FAILED, found.code if found.code in _REFUSALS else INVALID)
        running[-1].committed(channel=request.channel, request=request.number)
        return found
