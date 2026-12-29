"""The console's writing routes on the operator app (``docs/work/M13-6.md`` decisions 1 to 5).

They exist exactly when the read routes do. One route per method takes *anything* after
``/api/sources/`` and the path is parsed here, so the framework's own answer never comes ahead of
the operator check. The path is the decoded one: an encoded slash is a slash.

**Order.** Phase one of the check, without a connection. The body, without a connection: read as a
stream, counted, within ``BRAIN_OPERATOR_TIMEOUT_SECONDS``. A transaction with phase two. Only then
any refusal: the path (404), the body (413, 422), and what the operation finds. The body is not
read for a path that names nothing, nor for a removal, which has none. A caller that is no operator
gets the 401, 403 or 503 of ``/metrics``, whatever it sent.

The raw body lives only while :meth:`ConsoleWriteRoutes._body` runs. Every refusal is logged once,
with its code and the source id at most.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from http import HTTPMethod
from typing import Any, Final
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from brain.config import Settings
from brain.core.source_secret_names_policy import is_field
from brain.operations import console_body_policy as rules
from brain.operations import operator_access
from brain.operations.console_actions import Answer, Ask
from brain.operations.console_checks import ConsoleCheck
from brain.operations.console_credentials import ConsoleCredentials
from brain.operations.console_dry_run import ConsoleTest
from brain.operations.console_routes import SOURCE_REST, SOURCES, ConsoleReads, source_id_of
from brain.operations.console_sync import ConsoleSync
from brain.operations.console_writes import ConsoleWrites
from brain.operations.onboard_source import NOT_FOUND, Refused
from brain.operations.read_snapshot import Connection
from brain.operations.request_body_policy import Refused as RequestRefused
from brain.operations.test_place import Place

_POSTED: Final = frozenset(
    {rules.APPROVE, rules.UNAPPROVE, rules.TEST, rules.ENABLE, rules.DISABLE, rules.SYNC}
)
_CREDENTIALS: Final = "credentials"

_log = logging.getLogger("brain.operations.console")


@dataclass(frozen=True)
class Target:
    """What a path names. ``action`` is ``unknown`` when it names nothing of the contract."""

    action: str
    source_id: UUID | None = None
    field: str | None = None


NOWHERE: Final = Target(rules.UNKNOWN)


def posted(rest: str) -> Target:
    """``check``, or ``{id}/`` and one of :data:`_POSTED`."""
    if rest == rules.CHECK:
        return Target(rules.CHECK)
    text, _, action = rest.partition("/")
    source_id = source_id_of(text)
    return NOWHERE if source_id is None or action not in _POSTED else Target(action, source_id)


def put(rest: str) -> Target:
    """``{id}`` or ``{id}/credentials/{field}``."""
    text, *inner = rest.split("/")
    source_id = source_id_of(text)
    if source_id is None:
        return NOWHERE
    if not inner:
        return Target(rules.EDIT, source_id)
    if len(inner) == 2 and inner[0] == _CREDENTIALS and is_field(inner[1]):
        return Target(rules.CREDENTIAL, source_id, inner[1])
    return NOWHERE


def removed(rest: str) -> Target:
    """``{id}``."""
    source_id = source_id_of(rest)
    return NOWHERE if source_id is None else Target(rules.REMOVE, source_id)


_MEANT: Final[Mapping[str, Callable[[str], Target]]] = {
    HTTPMethod.POST: posted,
    HTTPMethod.PUT: put,
    HTTPMethod.DELETE: removed,
}


def target_of(method: str, rest: str) -> Target:
    """What ``rest``, all after ``/api/sources/``, means for a writing ``method``. The routes ask
    this, and so does the door of the operator MCP server (``brain.operations.operator_door``)."""
    meant = _MEANT.get(method)
    return NOWHERE if meant is None else meant(rest)


async def _nothing(conn: Connection) -> None:
    """A transaction only to confirm the operator, before a refusal that needs no read."""


class ConsoleWriteRoutes:
    """What the routes need; built once per app. Holds no caller and no part of a request."""

    def __init__(self, settings: Settings, console: ConsoleReads, place: Place) -> None:
        # One directory object for reads and writes: at most one thread in the directory.
        parts = (settings, console.reads, console.connector_types, console.clock, console.directory)
        credentials = ConsoleCredentials(*parts)
        writes, checks = ConsoleWrites(*parts, credentials.under_way), ConsoleCheck(*parts)
        self.writes = writes  # the steps of requests write through it, and see the same stores
        self.reads = console.reads
        self.operations: Mapping[str, Callable[[Ask], Awaitable[Answer]]] = {
            rules.ADD: writes.add,
            rules.CHECK: checks.check,
            rules.EDIT: writes.edit,
            rules.CREDENTIAL: credentials.credential,
            rules.APPROVE: writes.approve,
            rules.UNAPPROVE: checks.unapprove,
            rules.TEST: ConsoleTest(*parts, place).test,
            rules.ENABLE: writes.enable,
            rules.DISABLE: writes.disable,
            rules.SYNC: ConsoleSync(*parts).sync,
            rules.REMOVE: writes.remove,
        }

    def __repr__(self) -> str:
        return "<ConsoleWriteRoutes>"

    async def _body(self, request: Request, action: str) -> dict[str, Any]:
        """The checked body, or :class:`Refused`. ``Content-Length`` is not believed."""
        if action == rules.REMOVE:
            return {}
        limit = rules.MAX_CREDENTIAL_BYTES if action == rules.CREDENTIAL else rules.MAX_BYTES
        raw = bytearray()
        async with asyncio.timeout(self.reads.timeout):
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > limit:
                    raise Refused(rules.TOO_LARGE, rules.TOO_LARGE)
        return rules.parse(action, bytes(raw))

    async def _operate(self, request: Request, target: Target, ask: Ask) -> Answer:
        try:
            if target is NOWHERE:
                raise Refused(NOT_FOUND, NOT_FOUND)
            ask.body = await self._body(request, target.action)
            if not ask.person and rules.too_large_to_walk(ask.body):
                raise Refused(rules.TOO_LARGE, rules.TOO_LARGE)
        except Refused as error:
            refused = error
        else:
            return await self.operations[target.action](ask)
        await self.reads.read_as(ask.operator, _nothing, ask.budget)
        raise refused

    async def answer(self, request: Request, target: Target) -> JSONResponse:
        """The whole answer, a refusal of the contract, or a fixed 401, 403 or 503."""
        door = operator_access.door_of(request.scope)
        operator = await self.reads.authenticate(request.headers.getlist("authorization"), door)
        operator = replace(operator, stops=target.action == rules.DISABLE)
        started = asyncio.get_running_loop().time()
        action, budget = target.action, self.reads.budget()
        ask = Ask(operator, action, target.source_id, target.field, {}, budget, started, door=door)
        failed: HTTPException | None = None
        status: int
        content: dict[str, Any]
        try:
            status, content = await self._operate(request, target, ask)
            return JSONResponse(content, status_code=status)
        except HTTPException as error:
            failed = error  # one of the fixed answers, logged where it was made
        except RequestRefused as error:  # an edit that a person has to confirm was not stored
            status, content = error.answer(asking=True)
            ask.log(logging.INFO, "console write refused", code=error.code)
        except Refused as error:
            status, content = rules.refusal(action, error)
            ask.source_id = ask.source_id or error.source_id
            ask.log(logging.INFO, "console write refused", code=content["error"]["code"])
        except Exception as error:
            failed = operator_access.unavailable(type(error).__name__)
        if failed is not None:
            raise failed from None  # outside the handler: no chained exception
        return JSONResponse(content, status_code=status)


def _target(request: Request) -> Target:
    return target_of(request.method, request.path_params["source_id"])


def add_write_routes(app: FastAPI, console: ConsoleWriteRoutes) -> None:
    @app.post(SOURCES)
    async def add_source(request: Request) -> JSONResponse:
        return await console.answer(request, Target(rules.ADD))

    @app.post(SOURCE_REST)
    async def post_source(request: Request) -> JSONResponse:
        return await console.answer(request, _target(request))

    @app.put(SOURCE_REST)
    async def put_source(request: Request) -> JSONResponse:
        return await console.answer(request, _target(request))

    @app.delete(SOURCE_REST)
    async def remove_source(request: Request) -> JSONResponse:
        return await console.answer(request, _target(request))
