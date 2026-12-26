"""The requests of an operator as the routes show them (``docs/work/M13-29.md`` decision 7): the
list and one request, each from one snapshot.

The list reads short rows alone: the names of the steps and not what they say, and of a source its
id, name, type and state, and no settings. So what a request holds does not add to it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from brain.core.catalog import secret_bindings
from brain.core.operator_requests import count_waiting, get, list_requests
from brain.operations.console_answer_calc import Directory
from brain.operations.console_reads import CredentialDirectory, UnreadableSettings, read_source
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import (
    WAITING,
    Found,
    LineSource,
    list_answer,
    one_answer,
)
from brain.operations.request_body_policy import NOT_FOUND, Page, Refused

_SOURCES: Final = (
    "SELECT s.id, s.name, s.connector_type, s.enabled, s.removed_at, "
    "EXISTS (SELECT 1 FROM sync_runs AS r WHERE r.source_id = s.id) FROM sources AS s "
    "WHERE s.id = ANY (%s)"
)
_NOTHING: Final = Directory(configured=False, held=None)


async def line_sources(conn: Connection, ids: Collection[UUID]) -> dict[UUID, LineSource]:
    """These sources without their settings."""
    cursor = await conn.execute(_SOURCES, (list(ids),))
    return {row[0]: LineSource(*row) for row in await cursor.fetchall()}


class RequestReads:
    """Built once per app. Holds no caller and no part of an answer."""

    def __init__(
        self,
        reads: OperatorReads,
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
        settings_named: str | None,
    ) -> None:
        self._reads = reads
        self._clock = clock
        self._directory = directory
        self._settings_named = settings_named

    def __repr__(self) -> str:
        return "<RequestReads>"

    async def listed(self, operator: Operator, page: Page) -> dict[str, Any]:
        """``ListAnswer``."""

        async def action(conn: Connection) -> dict[str, Any]:
            now = self._clock()  # after the check
            lines = await list_requests(conn, page.states, page.before, page.limit)
            more = len(lines) == page.limit and bool(
                await list_requests(conn, page.states, lines[-1].number, 1)
            )
            ids = {line.source_id for line in lines if line.source_id is not None}
            sources = await line_sources(conn, ids)
            waiting = await count_waiting(conn)
            return list_answer(lines, sources, now, more=more, waiting=waiting)

        return await self._reads.read_as(operator, action)

    async def one(self, operator: Operator, number: int | None) -> dict[str, Any]:
        """The answer for one request, or :class:`Refused`. ``number`` is None for a path that has
        none. The files are looked at when the snapshot has ended."""

        async def action(conn: Connection) -> tuple[datetime, Found | None]:
            now = self._clock()  # after the check
            return now, None if number is None else await self._found(conn, number)

        now, found = await self._reads.read_as(operator, action)
        if found is None:
            raise Refused(NOT_FOUND)
        directory = _NOTHING
        if found.facts is not None:
            directory = await self._directory.read([found.facts.overview.id])
        return one_answer(found, now, directory)

    async def _found(self, conn: Connection, number: int) -> Found | None:
        request = await get(conn, number)
        if request is None:
            return None
        off = not await self._reads.may_act(conn, request.asked_by)
        source_id = request.source_id
        if source_id is None:
            return Found(request, None, off)
        source = (await line_sources(conn, [source_id]))[source_id]
        if request.state != WAITING:
            return Found(request, source, off)
        try:
            facts = await read_source(conn, source_id, settings_named=self._settings_named)
        except UnreadableSettings:  # the request can still be rejected
            return Found(request, source, off)
        binding = await secret_bindings.get(conn, source_id)
        return Found(request, source, off, facts, binding)
