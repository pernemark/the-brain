"""The console's read routes on the operator app (``docs/work/M13-5.md`` decisions 1 to 4).

``GET /api/sources`` and ``GET /api/sources/{id}``, only when the composition root passes the
connector types. Both go through ``operator_read``: the same check, bound and fixed 401, 403 and
503 as ``/metrics``. Every source's name and settings are shown to an operator, and to nobody else.

- The 404 is given only after both phases of the check, and is the same for an unknown id and for
  a value that is no lower-case UUID with dashes, so nobody but an operator can test an id. The
  route takes *anything* after ``/api/sources/`` (slashes, a trailing slash and line breaks
  included), so that no such path gets the framework's own answer ahead of the check. The answer
  never repeats the value.
- The files are read after the snapshot has ended and its connection is back in the pool.
- Nothing is kept between requests. A failure anywhere is the fixed 503, never a part of an answer.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Collection
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.convertors import Convertor, register_url_convertor

from brain.config import Settings
from brain.core.catalog.source_overview import SourceOverview, overview
from brain.core.principals import is_name
from brain.operations import operator_access
from brain.operations.console_answer_calc import SourceFacts, detail_answer, list_answer
from brain.operations.console_reads import CredentialDirectory, note_unreadable, read_source
from brain.operations.console_settings_policy import settings_digest
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection

SOURCES: Final = "/api/sources"
SOURCE_REST: Final = SOURCES + "/{source_id:operator_rest}"  # everything after it, unparsed
NOT_FOUND: Final = {
    "error": {"code": "not_found", "field": None, "message": "There is no such source."}
}
_UUID: Final = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class InvalidConnectorTypes(ValueError):
    """``connector_types`` holds a value that is no connector type name. Fixed text."""


class _Anything(Convertor[str]):
    """The rest of the path, whatever it is. The framework's ``path`` stops at a line break: such
    a path would match no route, or match without its last character."""

    regex = r"[\s\S]*"

    def convert(self, value: str) -> str:
        return value

    def to_string(self, value: str) -> str:
        return value


register_url_convertor("operator_rest", _Anything())


def checked_types(connector_types: Collection[str]) -> tuple[str, ...]:
    """The type names, sorted and distinct; raises with fixed text for anything else."""
    # A plain text is a collection of one-letter names: a mistake, not a list of types.
    if isinstance(connector_types, str) or not all(is_name(each) for each in connector_types):
        raise InvalidConnectorTypes("a connector type is not a valid type name")
    return tuple(sorted(set(connector_types)))


def source_id_of(text: str) -> UUID | None:
    """The id, only in the one form the API gives out."""
    return UUID(text) if _UUID.fullmatch(text) else None


class ConsoleReads:
    """What the two routes need; built once per app. Holds no caller and no part of an answer."""

    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        connector_types: Collection[str],
        clock: Callable[[], datetime],
    ) -> None:
        self.reads = reads
        self.connector_types = checked_types(connector_types)
        self.clock = clock
        self.directory = CredentialDirectory(settings)
        self.settings_named = settings.embeddings_credential_ref
        self.purge_window = settings.purge_retention_seconds

    def __repr__(self) -> str:
        return "<ConsoleReads>"

    async def list_sources(self, authorization: list[str], door: str) -> JSONResponse:
        async def catalog(conn: Connection) -> tuple[datetime, list[SourceOverview]]:
            now = self.clock()  # after the check
            named = self.settings_named
            return now, await overview(
                conn, settings_named=named, include_removed=True, derive=settings_digest
            )

        now, found = await self.reads.read(authorization, door, catalog)
        for each in found:
            if each.unreadable:
                note_unreadable(each.id)

        async def answer() -> dict[str, Any]:
            directory = await self.directory.read([each.id for each in found])
            return list_answer(found, self.connector_types, now, directory)

        return await _rendered(answer)

    async def one_source(self, authorization: list[str], door: str, text: str) -> JSONResponse:
        async def catalog(conn: Connection) -> tuple[datetime, SourceFacts | None]:
            now = self.clock()  # after the check
            source_id = source_id_of(text)
            if source_id is None:
                return now, None
            return now, await read_source(conn, source_id, settings_named=self.settings_named)

        now, facts = await self.reads.read(authorization, door, catalog)
        if facts is None:
            return JSONResponse(NOT_FOUND, status_code=404)

        async def answer() -> dict[str, Any]:
            directory = await self.directory.read([facts.overview.id])
            return detail_answer(facts, now, directory)

        return await _rendered(answer)


async def _rendered(answer: Callable[[], Awaitable[dict[str, Any]]]) -> JSONResponse:
    """The whole answer as a 200, or the fixed 503 when building or rendering it failed."""
    failed: HTTPException
    try:
        return JSONResponse(await answer())
    except Exception as exc:
        failed = operator_access.unavailable(type(exc).__name__)
    raise failed from None  # outside the handler: no chained exception


def _asks(request: Request) -> tuple[list[str], str]:
    """What phase one of the check is given."""
    return request.headers.getlist("authorization"), operator_access.door_of(request.scope)


def add_console_routes(app: FastAPI, console: ConsoleReads) -> None:
    @app.get(SOURCES)
    async def list_sources(request: Request) -> JSONResponse:
        return await console.list_sources(*_asks(request))

    @app.get(SOURCE_REST)
    async def one_source(request: Request) -> JSONResponse:
        text = request.path_params["source_id"]
        return await console.one_source(*_asks(request), text)
