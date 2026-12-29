"""A person confirms or rejects what a client asked for (``docs/work/M13-18.md`` decisions 3, 4 and
9), each in one transaction. The routes let the door ``console`` alone come here.

**Confirming** locks the source, when the request has one, then compares, and the first look that
fails answers. What it looks at is what ``GET`` shows (:meth:`RequestReads.found`,
:func:`why_not`), read again under the lock, so the two cannot disagree. The mark ``unconfirmed``
goes in the same transaction, after every look: when the core says no all the same, everything is
rolled back, the mark too. A removal and a retirement use no setting and leave it
(``docs/work/M13-25.md`` decision 4).

**Rejecting** looks at the state alone: it carries nothing out, so it works whatever became of the
source, of the steps and of the one who asked.

Lock order: the source, then the request.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Final

from brain.core import operator_requests
from brain.core.catalog import source_confirmation, sources
from brain.operations.console_answer_calc import Directory, shown_time
from brain.operations.console_reads import CredentialDirectory
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import (
    Found,
    digest_of,
    request_answer,
    state_shown,
    why_not,
)
from brain.operations.request_asking import Changed
from brain.operations.request_body_policy import (
    ASKER_OFF,
    CHANGED,
    INVALID,
    NOT_COUNTED,
    NOT_FOUND,
    REMOVED,
    Refused,
    Shown,
)
from brain.operations.request_reads import RequestReads
from brain.operations.request_shown_policy import KEEPS_MARK
from brain.operations.request_steps_policy import CREDENTIALS, stored_refusal
from brain.operations.request_writes import RequestTransactions, line_of, note, over

_SOONER: Final = frozenset({ASKER_OFF, REMOVED, NOT_COUNTED})
_NO_FILES: Final = Directory(configured=False, held=None)


class RequestDecisions(RequestTransactions):
    """What a person does. ``wake`` is called once a confirmation is committed."""

    def __init__(
        self,
        reads: OperatorReads,
        clock: Callable[[], datetime],
        wake: Callable[[], None],
        shown: RequestReads,
        directory: CredentialDirectory,
    ) -> None:
        super().__init__(reads, clock, wake)
        self._shown = shown
        self._directory = directory

    async def confirm(self, operator: Operator, number: int, shown: Shown) -> dict[str, Any]:
        """Let it be carried out; ``RequestAnswer``, or :class:`Refused` with nothing changed."""

        async def action(conn: Connection) -> Changed:
            source_id = (await line_of(conn, number)).source_id
            if source_id is not None:
                await sources.lock_state(conn, source_id)  # reads no settings
            found = await self._shown.found(conn, number, operator.name)
            if found is None:
                raise Refused(NOT_FOUND)
            if found.request.source_id != source_id:  # another request by now, unlocked
                raise Refused(CHANGED)
            await self._look(found, shown)
            keeps = KEEPS_MARK.issuperset(step["action"] for step in found.request.steps)
            if source_id is not None and not keeps:
                await source_confirmation.confirm(conn, source_id)
            done = await operator_requests.confirm(conn, number, operator.name, shown.digest)
            line = await line_of(conn, number)
            if not done:
                raise over(line)  # rolls the mark back
            return await self._after(conn, line)

        found = await self._write(operator, action)
        if isinstance(found, Refused):
            raise found
        self._wake()
        note("confirmed", found[0], operator.name)
        return request_answer(*found)

    async def _look(self, found: Found, shown: Shown) -> None:
        """What a person was shown is what there is, and can be confirmed; or :class:`Refused`. The
        order is that of the table in decision 4."""
        request, digest = found.request, digest_of(found)
        reason = why_not(found, digest)
        if reason == "state":
            raise over(request)
        if shown.asked_at != shown_time(request.asked_at):
            raise Refused(CHANGED)
        if reason in _SOONER:
            raise Refused(reason)
        if not shown.digest == request.settings_digest == digest:
            raise Refused(CHANGED)  # also when the settings cannot be read
        files = _NO_FILES
        if found.waits_for is not None:
            files = await self._directory.look(found.waits_for)
        if shown.state != state_shown(found, files):
            raise Refused(CHANGED)
        if reason is not None:
            raise Refused(INVALID)
        # Every field that a step names is stored: what was listed under the lock of the source,
        # which is what the person was shown.
        for step in request.steps:
            if step["action"] == CREDENTIALS and request.source_id is not None:
                refusal = stored_refusal(step["fields"], files, request.source_id)
                if refusal is not None:
                    raise Refused(refusal)

    async def reject(self, operator: Operator, number: int) -> dict[str, Any]:
        """Say no to what waits; ``RequestAnswer``, or :class:`Refused`."""

        async def action(conn: Connection) -> Changed:
            done = await operator_requests.reject(conn, number, operator.name)
            line = await line_of(conn, number)
            if not done:
                raise over(line)
            return await self._after(conn, line)

        found = await self._write(operator, action)
        if isinstance(found, Refused):
            raise found
        note("rejected", found[0], operator.name)
        return request_answer(*found)
