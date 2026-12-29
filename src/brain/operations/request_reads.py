"""The requests of an operator as the routes show them (``docs/work/M13-29.md`` decision 7): the
list and one request, each from one snapshot. And the source of a request under its lock, for
whoever asks and whoever carries it out.

The list reads short rows alone: the names of the steps and not what they say, and of a source its
id, name, type and state, and no settings. So what a request holds does not add to it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from brain.core.catalog import secret_bindings, sources
from brain.core.catalog.sources import Source
from brain.core.operator_request_policy import CONSOLE
from brain.core.operator_requests import count_waiting, get, list_requests
from brain.operations.console_answer_calc import Directory
from brain.operations.console_reads import (
    CredentialDirectory,
    UnreadableSettings,
    note_unreadable,
    read_source,
)
from brain.operations.console_settings_policy import source_digest
from brain.operations.onboard_source import REMOVED, locked
from brain.operations.onboard_source import Refused as SourceRefused
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import (
    WAITING,
    Found,
    LineSource,
    list_answer,
    one_answer,
)
from brain.operations.request_body_policy import CHANGED, NOT_FOUND, Page, Refused
from brain.operations.request_proposed import Proposals

_SOURCES: Final = (
    "SELECT s.id, s.name, s.connector_type, s.enabled, s.removed_at, "
    "EXISTS (SELECT 1 FROM sync_runs AS r WHERE r.source_id = s.id), s.updated_at "
    "FROM sources AS s WHERE s.id = ANY (%s)"
)
_NOTHING: Final = Directory(configured=False, held=None)


async def line_sources(conn: Connection, ids: Collection[UUID]) -> dict[UUID, LineSource]:
    """These sources without their settings."""
    cursor = await conn.execute(_SOURCES, (list(ids),))
    return {row[0]: LineSource(*row) for row in await cursor.fetchall()}


async def locked_source(conn: Connection, source_id: UUID) -> tuple[Source, str]:
    """The live source, its row locked until the caller's transaction ends, and the digest of its
    settings. Else onboarding's ``Refused``: ``not_found``, ``removed``, or ``changed`` for settings
    that cannot be read, which are those of no digest. A database that does not answer is none of
    these."""
    state = await sources.lock_state(conn, source_id)  # reads no settings
    if state is None:
        raise SourceRefused(NOT_FOUND, "unknown source")
    if state.removed_at is not None:
        raise SourceRefused(REMOVED, "the source was removed", source_id=source_id)
    try:
        row = await locked(conn, source_id)
        return row, source_digest(row)
    except (ValueError, RecursionError):  # what Python does not read; its text could show it
        note_unreadable(source_id)
    raise SourceRefused(CHANGED, "the settings cannot be read", source_id=source_id)


class RequestReads:
    """Built once per app. Holds no caller and no part of an answer."""

    def __init__(
        self,
        reads: OperatorReads,
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
        settings_named: str | None,
        proposals: Proposals,
    ) -> None:
        self._reads = reads
        self._clock = clock
        self._directory = directory
        self._settings_named = settings_named
        self._proposals = proposals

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
            person = operator.door == CONSOLE
            found = (
                None
                if number is None
                else await self.found(conn, number, operator.name, person=person)
            )
            return now, found

        now, found = await self._reads.read_as(operator, action)
        if found is None:
            raise Refused(NOT_FOUND)
        directory = _NOTHING
        if found.waits_for is not None:
            directory = await self._directory.read([found.waits_for])
        return one_answer(found, now, directory)

    async def found(
        self, conn: Connection, number: int, reader: str, *, person: bool = True
    ) -> Found | None:
        """What ``reader`` is shown of this request, but for the files; None when there is none.
        ``conn`` is in one snapshot, or holds the lock of the source."""
        request = await get(conn, number)
        if request is None:
            return None
        off = not await self._reads.may_act(conn, request.asked_by)
        source_id = request.source_id
        source = None
        if source_id is not None:
            source = (await line_sources(conn, [source_id]))[source_id]
        if request.state != WAITING:
            return Found(request, source, off)
        facts, binding, approved = None, None, None
        if source_id is not None:
            try:
                facts = await read_source(conn, source_id, settings_named=self._settings_named)
            except UnreadableSettings:  # the request can still be rejected
                facts = None
            bound = await secret_bindings.get_bound(conn, source_id)
            if facts is None:
                approved = secret_bindings.approved_at(bound, None)
            else:
                binding = None if bound is None else bound.binding
                approved = facts.overview.approved_at
        name = None if source is None else source.name
        proposed = await self._proposals.of(conn, request, name, facts, person)
        counted = await self._proposals.counted(conn, proposed)
        return Found(request, source, off, facts, binding, approved, reader, proposed, counted)
