"""Asking for something that is carried out later, and taking it back (``docs/work/M13-29.md``
decision 2), each in one transaction.

**Nothing that needs a person is stored here,** nor anything that this process does not carry out:
:data:`CARRIED_OUT` is the list. Whether a person is needed is worked out from the steps and from
the mark of the source, which is read under its lock; no caller says it. The channel is the door
and the one who asks is its token's name, so no body can give either.

Lock order: the source, then the request. The bounds hold one lock for all who ask, so the
transaction ends directly after ``ask``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, Final

from brain.core import operator_requests
from brain.core.operator_request_policy import ACTIONS, InvalidSteps, plan
from brain.core.operator_requests import RequestLine
from brain.operations import onboard_source
from brain.operations.console_settings_policy import source_digest
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import WAITING, LineSource, request_answer
from brain.operations.request_body_policy import (
    ALREADY_DECIDED,
    CHANGED,
    DIGEST,
    EXPIRED,
    INVALID,
    NOT_FOUND,
    NOT_YOURS,
    SOURCE,
    STEPS,
    Asked,
    Refused,
)
from brain.operations.request_reads import line_sources

CARRIED_OUT: Final = frozenset({"test"})
"""The actions that a tool can ask for now."""

_log = logging.getLogger("brain.operations.requests")

Changed = tuple[RequestLine, LineSource | None, datetime]


def note(event: str, line: RequestLine, operator: str) -> None:
    """The record of one event, in the words of the core's loop. No name of a source, no setting,
    argument, digest or report."""
    fields = {
        "event": event,
        "number": line.number,
        "actions": [action for action in line.actions if action in ACTIONS],
        "source_id": line.source_id and str(line.source_id),
        "channel": line.channel,
        "operator": operator,
    }
    _log.info("operator request", extra={"fields": fields})


def _needs_person(steps: object, channel: str, *, unconfirmed: bool) -> bool:
    try:
        return plan(steps, channel=channel, unconfirmed=unconfirmed).needs_person
    except InvalidSteps:
        raise Refused(INVALID, STEPS) from None


def _within_reach(asked: Asked, channel: str) -> None:
    """The steps are of the contract, and each is carried out by this process."""
    _needs_person(asked.steps, channel, unconfirmed=False)
    if any(step["action"] not in CARRIED_OUT for step in asked.steps):
        raise Refused(INVALID, STEPS)


class RequestWrites:
    """Built once per app. ``wake`` tells whoever carries requests out that there is one."""

    def __init__(
        self, reads: OperatorReads, clock: Callable[[], datetime], wake: Callable[[], None]
    ) -> None:
        self._reads = reads
        self._clock = clock
        self._wake = wake

    def __repr__(self) -> str:
        return "<RequestWrites>"

    async def _write(
        self, operator: Operator, action: Callable[[Connection], Any]
    ) -> Changed | Refused:
        """``action`` in one transaction. What it refuses comes back with all that it says."""
        refused: list[Refused] = []

        async def acted(conn: Connection) -> Any:
            try:
                return await action(conn)
            except Refused as error:
                refused.append(error)
                raise onboard_source.Refused(error.code, error.code) from None  # rolls back

        found = await self._reads.write(operator, acted, self._reads.budget())
        if isinstance(found, onboard_source.Refused):
            return refused[0] if refused else Refused(found.code, _place(found.code))
        changed: Changed = found
        return changed

    async def ask(self, operator: Operator, asked: Asked) -> dict[str, Any]:
        """Store the request; ``RequestAnswer``, or :class:`Refused` with nothing stored."""
        channel = operator.door
        _within_reach(asked, channel)
        source_id = asked.source_id
        if source_id is None:
            raise Refused(INVALID, SOURCE)
        if asked.expected_digest is None:
            raise Refused(INVALID, DIGEST)

        async def action(conn: Connection) -> Changed:
            row = await onboard_source.locked(conn, source_id)
            if source_digest(row) != asked.expected_digest:
                raise Refused(CHANGED)
            if _needs_person(asked.steps, channel, unconfirmed=row.unconfirmed):
                raise Refused(INVALID, STEPS)
            source = (await line_sources(conn, [row.id]))[row.id]
            now = self._clock()
            try:
                line = await operator_requests.ask(
                    conn,
                    channel=channel,
                    asked_by=operator.name,
                    steps=asked.steps,
                    source_id=row.id,
                    settings_digest=asked.expected_digest,
                    unconfirmed=row.unconfirmed,
                )
            except operator_requests.Refused as error:
                field = STEPS if error.code == INVALID else None
                raise Refused(
                    error.code, field, number=error.number, retry_after=error.retry_after
                ) from None
            return line, source, now

        found = await self._write(operator, action)
        if isinstance(found, Refused):
            raise found
        self._wake()
        note("asked", found[0], operator.name)
        return request_answer(*found)

    async def withdraw(self, operator: Operator, number: int | None) -> dict[str, Any]:
        """Take back what waits; ``RequestAnswer``, or :class:`Refused`."""

        async def action(conn: Connection) -> Changed:
            if number is None:
                raise Refused(NOT_FOUND)
            done = await operator_requests.withdraw(conn, number, operator.name)
            line = await _line(conn, number)
            if not done:
                raise _not_withdrawn(line, operator.name)
            source = None
            if line.source_id is not None:
                source = (await line_sources(conn, [line.source_id]))[line.source_id]
            return line, source, self._clock()

        found = await self._write(operator, action)
        if isinstance(found, Refused):
            raise found
        note("withdrawn", found[0], operator.name)
        return request_answer(*found)


def _place(code: str) -> str | None:
    """The field of a refusal that onboarding gave for the source."""
    return SOURCE if code in (onboard_source.NOT_FOUND, onboard_source.INVALID) else None


async def _line(conn: Connection, number: int) -> RequestLine:
    """This request without what its steps say."""
    found = await operator_requests.list_requests(conn, None, number + 1, 1)
    if not found or found[0].number != number:
        raise Refused(NOT_FOUND)
    return found[0]


def _not_withdrawn(line: RequestLine, by: str) -> Exception:
    """Why ``by`` could not take the request back."""
    if line.state == EXPIRED:
        return Refused(EXPIRED)
    if line.state != WAITING:
        return Refused(ALREADY_DECIDED)
    if line.asked_by != by:
        return Refused(NOT_YOURS)
    return LookupError("a request that waits was not withdrawn")
