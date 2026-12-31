"""The routes of the reading service identities for the operator MCP server
(``docs/work/M12-85.md``): two reads, ``disable``, and the two sets. They answer the door ``mcp``
alone; the console's page has no form for them. A client asks for ``identity_add`` and
``identity_enable`` with the route of the requests.

**A set is made at once only when it gives nothing new.** The digest of what was read is
sent back; it is compared, and the two sets with it, under the lock of the identity. A set that
gives something, also one that takes something else away with it, is stored as a request that a
person confirms, and answered 202.

**A set is as large as the step that holds it** (M13-42): the JSON of a stored request, as the
table counts it. A larger one is ``too_large`` with its field, whether it would be made at once or
wait, and before the identity is read, so the answer says nothing of what is held. The body has
the same bound; only one written with more bytes than its step meets it.

**No principal is in an answer:** they can be addresses of people. A client gets numbers.

Order and refusals are those of ``request_routes``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from brain.core.operator_request_policy import MCP, InvalidSteps, plan
from brain.core.operator_request_row import document_of
from brain.core.operator_requests import MAX_STEPS_BYTES
from brain.operations import identity_commands, operator_access
from brain.operations import request_body_policy as rules
from brain.operations import service_identity_commands as commands
from brain.operations.command_step import Step
from brain.operations.console_routes import ConsoleReads
from brain.operations.operator_read import Operator
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import request_answer
from brain.operations.request_asking import stored
from brain.operations.request_body_policy import Refused
from brain.operations.request_routes import ACCEPTED, OK, Answer, answered, body_of
from brain.operations.request_shown_policy import IDENTITY_SET_PRINCIPALS, IDENTITY_SET_SOURCES
from brain.operations.request_writes import RequestTransactions, note

IDENTITIES: Final = "/api/identities"
IDENTITY: Final = "/api/identity"
DISABLE: Final = IDENTITY + "/disable"
SET_SOURCES: Final = IDENTITY + "/sources"
SET_PRINCIPALS: Final = IDENTITY + "/principals"
_CLIENT: Final = (operator_access.MCP,)
_ACTIONS: Final = {
    commands.SOURCES: IDENTITY_SET_SOURCES,
    commands.PRINCIPALS: IDENTITY_SET_PRINCIPALS,
}
_STEP: Final = 0  # of no request: nothing is extended, and no request is passed over


async def _no_lease() -> None:
    """A route has no request of its own."""


def _refusal(refused: commands.Refused, kind: str) -> Refused:
    """The refusal of a command, in the words of the routes."""
    match refused.code:
        case commands.UNKNOWN:
            return Refused(rules.NOT_FOUND, rules.NAME)
        case commands.CHANGED:
            return Refused(rules.CHANGED, rules.DIGEST)
        case commands.REMOVED:
            return Refused(rules.REMOVED, rules.SOURCES)
        case commands.NO_SOURCE:
            return Refused(rules.INVALID, rules.SOURCES)
        case commands.OPERATOR:
            return Refused(rules.INVALID, rules.NAME)
        case _:
            return Refused(rules.INVALID, kind)


class IdentityRoutes(RequestTransactions):
    """Built once per app. Holds no caller and no part of a request."""

    def __init__(
        self, console: ConsoleReads, clock: Callable[[], datetime], wake: Callable[[], None]
    ) -> None:
        super().__init__(console.reads, clock, wake)

    def __repr__(self) -> str:
        return "<IdentityRoutes>"

    async def _listing(self, operator: Operator, request: Request) -> Answer:
        if request.scope["query_string"]:
            raise Refused(rules.INVALID)

        async def action(conn: Connection) -> list[commands.Fields]:
            return await commands.listing(conn, self._reads.operators)

        return OK, {"identities": await self._reads.read_as(operator, action)}

    async def _one(self, operator: Operator, request: Request) -> Answer:
        name = request.query_params.get("name")
        if list(request.query_params.keys()) != ["name"] or name is None:
            raise Refused(rules.INVALID, rules.NAME)

        async def action(conn: Connection) -> commands.Fields | None:
            try:
                found = await commands.show(conn, name, self._reads.operators)
            except commands.Refused:
                return None
            principals: Any = found["principals"]
            return {**found, "principals": len(principals)}

        found = await self._reads.read_as(operator, action)
        if found is None:
            raise Refused(rules.NOT_FOUND, rules.NAME)
        return OK, {"identity": found}

    async def _disable(self, operator: Operator, request: Request) -> Answer:
        raw = await body_of(request, rules.MAX_EMPTY_BYTES, self._reads.timeout)
        name = rules.fields(raw, rules.NAME)[rules.NAME]
        if type(name) is not str:
            raise Refused(rules.INVALID, rules.NAME)
        step = Step(_STEP, _no_lease)

        async def action(conn: Connection) -> commands.Fields | None:
            try:
                return await commands.disable(conn, name, self._reads.operators, step)
            except commands.Refused as refused:
                raise _refusal(refused, rules.NAME) from None
            except identity_commands.NotEnded as left:
                if left.unknown:
                    raise Refused(rules.NOT_FOUND, rules.NAME) from None
                return None  # what was switched off is committed

        written = await self._write(operator, action)
        if isinstance(written, Refused):
            raise written
        step.committed(channel=operator.door)
        if written is None:
            raise Refused(rules.NOT_ENDED)
        return OK, dict(written)

    async def _set(self, operator: Operator, request: Request, kind: str) -> Answer:
        try:
            raw = await body_of(request, rules.MAX_ASK_BYTES, self._reads.timeout)
        except Refused as refused:
            raise Refused(refused.code, kind) from None  # `too_large`: say of which field
        body = rules.fields(raw, rules.NAME, rules.DIGEST, kind)
        asked = {"action": _ACTIONS[kind], **body}
        try:  # the shape of a step, whether it is stored as one or not
            (checked,) = plan([asked], channel=MCP, unconfirmed=False).steps
        except InvalidSteps:
            raise Refused(rules.INVALID) from None
        if document_of([checked], MAX_STEPS_BYTES) is None:  # before anything is compared
            raise Refused(rules.TOO_LARGE, kind)
        name, expected, values = checked[rules.NAME], checked[rules.DIGEST], checked[kind]
        step = Step(_STEP, _no_lease)

        async def action(conn: Connection) -> tuple[int, Any]:
            try:
                if commands.reserved(name, self._reads.operators):
                    raise commands.Refused(commands.OPERATOR)
                found = await commands.read(conn, name)
                if found.digest != expected:  # which way the set goes hangs on this
                    raise commands.Refused(commands.CHANGED)
                new = await commands.wanted(conn, kind, values)
                if not commands.difference(found, kind, new).added:
                    return OK, await self._taken(conn, kind, checked, step)
                locked = await commands.read(conn, name, lock=True)
                if locked.digest != expected:
                    raise commands.Refused(commands.CHANGED)
            except commands.Refused as refused:
                raise _refusal(refused, kind) from None
            line = await stored(conn, operator, [checked], None, None, None)
            return ACCEPTED, line

        done = await self._write(operator, action)
        if isinstance(done, Refused):
            raise done
        status, content = done
        if status == ACCEPTED:
            note("asked", content, operator.name)
            return ACCEPTED, request_answer(content, None, self._clock())
        step.committed(channel=operator.door)
        if content is None:
            raise Refused(rules.NOT_ENDED)
        return OK, content

    async def _taken(
        self, conn: Connection, kind: str, asked: dict[str, Any], step: Step
    ) -> commands.Fields | None:
        """A set that gives nothing new, made now; None when it is written and the requests that
        would undo it are not ended."""
        name = asked[rules.NAME]
        try:
            written = await commands.change(
                *(conn, name, kind, asked[kind], self._reads.operators),
                expected=asked[rules.DIGEST],
                step=step,
            )
        except commands.NotEnded:
            return None
        after = await commands.read(conn, name)
        removed: Any = written["removed"]
        return {
            **commands.summary(after),
            "digest": after.digest,
            "changed": written["changed"],
            "removed": len(removed),
        }

    async def set_sources(self, operator: Operator, request: Request) -> Answer:
        return await self._set(operator, request, commands.SOURCES)

    async def set_principals(self, operator: Operator, request: Request) -> Answer:
        return await self._set(operator, request, commands.PRINCIPALS)

    def add_to(self, app: FastAPI) -> None:
        def add(
            method: str,
            path: str,
            operate: Callable[[Operator, Request], Awaitable[Answer]],
        ) -> None:
            @app.api_route(path, methods=[method])
            async def identity(request: Request) -> JSONResponse:
                return await answered(self._reads, request, operate, _CLIENT)

        add("GET", IDENTITIES, self._listing)
        add("GET", IDENTITY, self._one)
        add("POST", DISABLE, self._disable)
        add("PUT", SET_SOURCES, self.set_sources)
        add("PUT", SET_PRINCIPALS, self.set_principals)
