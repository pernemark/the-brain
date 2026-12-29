"""The steps ``credentials``, ``approve`` and ``enable`` of a confirmed request
(``docs/work/M13-39.md`` decisions 4 to 6). Each is one transaction of the console's own writes.

**No step is a person's act.** Its :class:`Ask` has the channel of the request as its door, never
the operator's: that one is ``console``, since a person confirmed, and with it the step would take
the mark ``unconfirmed`` away. So a step holds the digest of the request against the locked row and
then looks, in :func:`_still`: the mark, a change since the confirmation, and the lease.

**A step begins before its transaction.** One that is stopped after it may have committed is
``unknown``, never ``not_started``: a source that is on must not be called that. What it refuses was
rolled back, and is ``failed``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from functools import partial
from typing import Any, Final

from fastapi import HTTPException

from brain.core.catalog.sources import Source
from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    INVALID,
    NOT_ALLOWED,
    STOPPED,
    UNAVAILABLE,
    UNKNOWN,
)
from brain.core.operator_requests import Request, extend
from brain.operations import onboard_source
from brain.operations.console_actions import Ask, Done
from brain.operations.console_body_policy import CHANGED, ENTRY_OFF
from brain.operations.console_writes import ConsoleWrites
from brain.operations.onboard_source import NOT_READY, REMOVED
from brain.operations.operator_read import Operator
from brain.operations.read_snapshot import Connection
from brain.operations.request_steps_policy import (
    APPROVE,
    CREDENTIALS,
    ENABLE,
    PERFORMER,
    Outcome,
    step_refusal,
)

CHANGED_SINCE: Final = "changed_since"
_REFUSALS: Final = frozenset(
    {CHANGED, CHANGED_SINCE, REMOVED, NOT_READY, ENTRY_OFF, INVALID, STOPPED}
)


async def _still(request: Request, conn: Connection, row: Source) -> None:
    """What every step looks at under the lock of its source, directly after the digest."""
    if row.unconfirmed:  # no step takes the mark away, and none is carried out on a row with it
        raise onboard_source.Refused(CHANGED, CHANGED)
    # Both times are the database's. Settings that were changed and changed back have the same
    # digest, and what is stored or approved may be for the others.
    if request.decided_at is None or row.updated_at > request.decided_at:
        raise onboard_source.Refused(CHANGED_SINCE, CHANGED_SINCE)
    if not await extend(conn, request.number, PERFORMER):  # the source first, then the request
        raise onboard_source.Refused(STOPPED, STOPPED)


class SetupSteps:
    """Built once per app. Holds no request."""

    def __init__(self, writes: ConsoleWrites) -> None:
        self._writes = writes

    def __repr__(self) -> str:
        return "<SetupSteps>"

    async def credentials(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        """Stores nothing: each field that was asked for has its file."""
        writes = self._writes

        async def look(ask: Ask) -> None:
            async def action(conn: Connection) -> Done:
                row = await writes.unchanged(conn, ask)
                directory = await writes.listed(ask)
                refusal = step_refusal(step["fields"], row.config, directory, row.id)
                if refusal is not None:
                    raise onboard_source.Refused(refusal, refusal)
                return Done(False, writes.clock())

            await writes.write(ask, action)

        return await self._carried(operator, request, CREDENTIALS, begun, look)

    async def approve(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        """The page's approval. The names are those of the locked row, never those of the step."""
        return await self._carried(operator, request, APPROVE, begun, self._writes.approve)

    async def enable(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        return await self._carried(operator, request, ENABLE, begun, self._writes.enable)

    async def _carried(
        self,
        operator: Operator,
        request: Request,
        action: str,
        begun: Callable[[], None],
        do: Callable[[Ask], Awaitable[object]],
    ) -> Outcome:
        source_id = request.source_id
        assert source_id is not None  # the loop has looked: these steps are about a source
        begun()
        body = {"expected_digest": request.settings_digest or ""}  # "" is the digest of nothing
        ask = Ask(
            operator,
            action,
            source_id,
            None,
            body,
            self._writes.reads.budget(),
            asyncio.get_running_loop().time(),
            door=request.channel,
        )
        ask.under_lock = partial(_still, request)
        ask.number = request.number
        try:
            await do(ask)
        except onboard_source.Refused as refused:  # rolled back
            return Outcome(FAILED, refused.code if refused.code in _REFUSALS else INVALID)
        except HTTPException as error:
            if error.status_code == 403:
                return Outcome(FAILED, NOT_ALLOWED)
            return Outcome(UNKNOWN, UNAVAILABLE)  # nobody knows whether it was committed
        return Outcome(DONE)
