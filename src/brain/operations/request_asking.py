"""The statements by which a request is stored (``docs/work/M13-29.md`` decision 2,
``docs/work/M13-25.md`` decisions 2 and 4), in the caller's transaction, for the route of the
requests (``request_writes``) and for that of a source whose edit a person has to confirm
(``console_writes``). The core's ``ask`` is the last statement of each: its bounds hold one lock
for all who ask.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from brain.core import operator_requests
from brain.core.catalog.sources import Source
from brain.core.operator_requests import RequestLine
from brain.operations import draft_bounds, onboard
from brain.operations.console_actions import Actions, Ask
from brain.operations.onboard_definition import Definition
from brain.operations.onboard_source import Refused as SourceRefused
from brain.operations.operator_read import Operator
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import LineSource
from brain.operations.request_body_policy import CHANGED, INVALID, STEPS, Refused
from brain.operations.request_reads import line_sources, locked_source
from brain.operations.request_shown_policy import EDIT

Changed = tuple[RequestLine, LineSource | None, datetime]


async def stored(
    conn: Connection,
    operator: Operator,
    steps: object,
    source_id: UUID | None,
    digest: str | None,
    unconfirmed: bool | None,
) -> RequestLine:
    """The new request, as the last statement of its transaction."""
    try:
        return await operator_requests.ask(
            conn,
            channel=operator.door,
            asked_by=operator.name,
            steps=steps,
            source_id=source_id,
            settings_digest=digest,
            unconfirmed=unconfirmed,
        )
    except operator_requests.Refused as error:
        field = STEPS if error.code == INVALID else None
        raise Refused(
            error.code, field, number=error.number, retry_after=error.retry_after
        ) from None


async def as_read(conn: Connection, source_id: UUID, digest: str | None) -> None:
    """The source of a removal, its row locked. A digest is that of its settings; none says that
    they cannot be read, which has to be so."""
    try:
        _, found = await locked_source(conn, source_id)
    except SourceRefused as error:
        if digest is None and error.code == CHANGED:
            return
        raise
    if digest != found:
        raise Refused(CHANGED)


async def store_edit(
    conn: Connection,
    operator: Operator,
    source: Source,
    expected_digest: str,
    step: Mapping[str, Any],
    now: datetime,
) -> Changed:
    """The request of an ``edit`` that only a person may make, in the transaction of the route of
    the source, which has locked it, compared the digest and made the whole check of the console
    (``docs/work/M13-25.md`` decision 2). The last statements of that transaction."""
    line_source = (await line_sources(conn, [source.id]))[source.id]
    line = await stored(conn, operator, [dict(step)], source.id, expected_digest, False)
    return line, line_source, now


async def ask_for_edit(
    actions: Actions, conn: Connection, ask: Ask, source: Source, wanted: Definition
) -> Changed:
    """Ask a person for the client's edit to ``wanted``, the settings as they would be stored:
    after the whole check that the console's edit makes, by the same functions, in a savepoint that
    is rolled back. So nothing is stored of what that refuses, and no record is written."""
    await draft_bounds.small_enough(conn, wanted.config)
    async with conn.transaction(force_rollback=True):
        await onboard.update(
            conn,
            source.id,
            wanted,
            actions.settings(),
            actions.connector_types,
            person=True,
            recorded=False,
        )
    step = {
        "action": EDIT,
        "settings": ask.body["settings"],
        "schedule": wanted.schedule,
        "reconcile_schedule": wanted.reconcile_schedule,
    }
    return await store_edit(
        conn, ask.operator, source, ask.body["expected_digest"], step, actions.clock()
    )
