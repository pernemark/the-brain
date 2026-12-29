"""The routes of the requests of an operator (``docs/work/M13-29.md`` decisions 2, 6 and 8; the
JSON is "The contract" in ``docs/work/M13-18.md``). They exist exactly when the console's do.

**The door.** Both list requests and look at one. Asking and withdrawing are for the door ``mcp``
alone, confirming and rejecting for the console alone (:data:`DOORS`), and anyone else is refused
before a byte of the body is read. Each action of :attr:`RequestRoutes.operations` has a route of
its own, so the table of the operator's tools has a line for each. Every other path below
``/api/requests/`` is a 404 once the operator check has passed; the door ``mcp`` answers none of
them (``operator_door``).

**Order,** as for the console's writes: phase one of the check without a connection, the door, the
body, a transaction with phase two, and only then any refusal.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import Any, Final
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.operations import operator_access
from brain.operations import request_body_policy as rules
from brain.operations.console_routes import ConsoleReads
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_body_policy import REQUESTS, Refused
from brain.operations.request_decisions import RequestDecisions
from brain.operations.request_proposed import Proposals
from brain.operations.request_reads import RequestReads
from brain.operations.request_writes import RequestWrites

ASK: Final = "ask"
WITHDRAW: Final = "withdraw"
CONFIRM: Final = "confirm"
REJECT: Final = "reject"
REQUEST_REST: Final = REQUESTS + "/{number:operator_rest}"  # everything after it, unparsed

OK: Final = 200
CREATED: Final = 201
ACCEPTED: Final = 202
Answer = tuple[int, dict[str, Any]]
_BOTH: Final = (operator_access.CONSOLE, operator_access.MCP)
_CLIENT: Final = (operator_access.MCP,)
_PERSON: Final = (operator_access.CONSOLE,)
DOORS: Final[Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {ASK: _CLIENT, WITHDRAW: _CLIENT, CONFIRM: _PERSON, REJECT: _PERSON}
)
"""Who may do what. That a person confirms is said here and nowhere else: the database knows only
that whoever confirms is not the one who asked."""

_log = logging.getLogger("brain.operations.requests")


async def _nothing(conn: Connection) -> None:
    """A snapshot only to confirm the operator, before a refusal that needs no read."""


async def _body(request: Request, limit: int, seconds: float) -> bytes:
    """The body, counted as it comes: ``Content-Length`` is not believed."""
    raw = bytearray()
    async with asyncio.timeout(seconds):
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > limit:
                raise Refused(rules.TOO_LARGE)
    return bytes(raw)


def _pairs(query: bytes) -> list[tuple[str, str]]:
    if not query:
        return []
    try:
        text = query.decode("ascii")
        return parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict")
    except ValueError:
        raise Refused(rules.INVALID) from None


async def answered(
    reads: OperatorReads,
    request: Request,
    operate: Callable[[Operator, Request], Awaitable[Answer]],
    doors: tuple[str, ...],
    *,
    asking: bool = False,
) -> JSONResponse:
    """The whole answer, a refusal of the contract, or a fixed 401, 403 or 503. The order is that
    of the module's text."""
    door = operator_access.door_of(request.scope)
    operator = await reads.authenticate(request.headers.getlist("authorization"), door)
    if door not in doors:
        raise operator_access.refusal(403)
    failed: HTTPException
    try:
        try:
            status, content = await operate(operator, request)
        except Refused as refused:
            # Nobody who is no operator any more is told why.
            await reads.read_as(operator, _nothing)
            status, content = refused.answer(asking=asking)
            fields = {"code": refused.code, "channel": door}
            _log.info("operator request refused", extra={"fields": fields})
        return JSONResponse(content, status_code=status)
    except HTTPException as error:
        failed = error  # one of the fixed answers, logged where it was made
    except Exception as error:
        failed = operator_access.unavailable(type(error).__name__)
    raise failed from None  # outside the handler: no chained exception


async def body_of(request: Request, limit: int, seconds: float) -> bytes:
    """:func:`_body`, for the routes of the reading identities."""
    return await _body(request, limit, seconds)


class RequestRoutes:
    """Built once per app. Holds no caller and no part of a request."""

    def __init__(self, console: ConsoleReads, wake: Callable[[], None]) -> None:
        self._reads = console.reads
        self._shown = RequestReads(
            console.reads,
            console.clock,
            console.directory,
            console.settings_named,
            Proposals(console.reads.operators, console.purge_window),
        )
        self._writes = RequestWrites(
            console.reads,
            console.clock,
            wake,
            settings_named=console.settings_named,
            configured=console.directory.configured,
        )
        self._decisions = RequestDecisions(
            console.reads, console.clock, wake, self._shown, console.directory
        )
        self.operations: Mapping[str, Callable[[Operator, Request], Awaitable[Answer]]] = {
            ASK: self._ask,
            WITHDRAW: self._withdraw,
            CONFIRM: self._confirm,
            REJECT: self._reject,
        }

    def __repr__(self) -> str:
        return "<RequestRoutes>"

    async def _ask(self, operator: Operator, request: Request) -> Answer:
        raw = await _body(request, rules.MAX_ASK_BYTES, self._reads.timeout)
        return CREATED, await self._writes.ask(operator, rules.asked(raw))

    async def _about(self, request: Request) -> tuple[int, bytes]:
        """The number in the path and the body, which is small."""
        number = rules.number_of(request.path_params["number"])
        if number is None:
            raise Refused(rules.NOT_FOUND)
        return number, await _body(request, rules.MAX_EMPTY_BYTES, self._reads.timeout)

    async def _withdraw(self, operator: Operator, request: Request) -> Answer:
        number, raw = await self._about(request)
        rules.nothing(raw)
        return OK, await self._writes.withdraw(operator, number)

    async def _confirm(self, operator: Operator, request: Request) -> Answer:
        number, raw = await self._about(request)
        return ACCEPTED, await self._decisions.confirm(operator, number, rules.shown(raw))

    async def _reject(self, operator: Operator, request: Request) -> Answer:
        number, raw = await self._about(request)
        rules.nothing(raw)
        return OK, await self._decisions.reject(operator, number)

    async def _list(self, operator: Operator, request: Request) -> Answer:
        page = rules.page_of(_pairs(request.scope["query_string"]))
        return OK, await self._shown.listed(operator, page)

    async def _one(self, operator: Operator, request: Request) -> Answer:
        if request.scope["query_string"]:
            raise Refused(rules.INVALID)
        number = rules.number_of(request.path_params["number"])
        return OK, await self._shown.one(operator, number)

    async def _nowhere(self, operator: Operator, request: Request) -> Answer:
        raise Refused(rules.NOT_FOUND)

    async def _answer(
        self,
        request: Request,
        operate: Callable[[Operator, Request], Awaitable[Answer]],
        doors: tuple[str, ...],
        *,
        asking: bool = False,
    ) -> JSONResponse:
        return await answered(self._reads, request, operate, doors, asking=asking)

    async def shown_list(self, request: Request) -> JSONResponse:
        return await self._answer(request, self._list, _BOTH)

    async def shown_one(self, request: Request) -> JSONResponse:
        return await self._answer(request, self._one, _BOTH)

    async def operate(self, action: str, request: Request) -> JSONResponse:
        asking = action == ASK
        return await self._answer(request, self.operations[action], DOORS[action], asking=asking)

    async def nowhere(self, request: Request) -> JSONResponse:
        return await self._answer(request, self._nowhere, _BOTH)


def path_of(action: str) -> str:
    """Where the action is asked for."""
    return REQUESTS if action == ASK else f"{REQUEST_REST}/{action}"


def add_request_routes(app: FastAPI, requests: RequestRoutes) -> None:
    def add(action: str) -> None:
        @app.post(path_of(action))
        async def operate(request: Request) -> JSONResponse:
            return await requests.operate(action, request)

    app.get(REQUESTS)(requests.shown_list)
    app.get(REQUEST_REST)(requests.shown_one)
    for each in requests.operations:
        add(each)
    app.post(REQUEST_REST)(requests.nowhere)
