"""The steps of a confirmed request that change a reading service identity
(``docs/work/M12-85.md``): ``identity_add``, ``identity_enable``, ``identity_set_sources`` and
``identity_set_principals``. Each is the command's own function, in the transaction and in the
order of ``request_operator_steps``: the operator, the lease, then the write.

A refusal is ``changed``, ``removed`` or ``invalid``, and the report has the function's own code.
**What was taken away while a request that would undo it goes on is never ``done``.**
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    INVALID,
    UNAVAILABLE,
    UNKNOWN,
)
from brain.core.operator_requests import Request
from brain.operations import identity_commands
from brain.operations import service_identity_commands as commands
from brain.operations.command_step import Step
from brain.operations.console_body_policy import CHANGED
from brain.operations.onboard_source import REMOVED
from brain.operations.operator_read import Operator
from brain.operations.read_snapshot import Connection
from brain.operations.request_operator_steps import OperatorSteps
from brain.operations.request_steps_policy import Outcome

_CODES: Final = {commands.CHANGED: CHANGED, commands.REMOVED: REMOVED}

Write = Callable[[Connection, Step], Awaitable[Mapping[str, Any]]]


class ReaderSteps(OperatorSteps):
    """Built once per app. Holds no request."""

    def __repr__(self) -> str:
        return "<ReaderSteps>"

    async def add(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            return await commands.add(conn, step["name"], self._reads.operators, running)

        return await self._reading(operator, request, begun, write)

    async def enable(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            listed = self._reads.operators
            return await commands.enable(
                conn, step["name"], step["expected_digest"], listed, running
            )

        return await self._reading(operator, request, begun, write)

    async def set_sources(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        return await self._set(operator, request, step, begun, commands.SOURCES)

    async def set_principals(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        return await self._set(operator, request, step, begun, commands.PRINCIPALS)

    async def _set(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
        kind: str,
    ) -> Outcome:
        async def write(conn: Connection, running: Step) -> Mapping[str, Any]:
            written = await commands.change(
                *(conn, step["name"], kind, step[kind], self._reads.operators),
                expected=step["expected_digest"],
                step=running,
            )
            return {"changed": written["changed"], "state": written["state"]}

        return await self._reading(operator, request, begun, write)

    async def _reading(
        self,
        operator: Operator,
        request: Request,
        begun: Callable[[], None],
        write: Write,
    ) -> Outcome:
        async def do(conn: Connection, running: Step) -> Outcome:
            try:
                written = await write(conn, running)
            except commands.Refused as refused:  # what it ran in is rolled back
                code = _CODES.get(refused.code, INVALID)
                return Outcome(FAILED, code, {"refused": refused.code})
            except (commands.NotEnded, identity_commands.NotEnded):
                return Outcome(UNKNOWN, UNAVAILABLE)
            report = {"changed": written["changed"], "state": written["state"]}
            return Outcome(DONE, None, report)

        return await self._carried(operator, request, begun, do)
