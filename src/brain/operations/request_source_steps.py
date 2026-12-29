"""The steps ``edit`` and ``remove`` of a confirmed request (``docs/work/M13-25.md`` decision 5):
the console's own ``edit`` and ``remove``, through an :class:`Ask` whose door is the channel of the
request, so that no person acts and the mark ``unconfirmed`` stays.

**``edit`` says that a person has confirmed** exactly these settings for this digest, by
``Ask.confirmed_by_a_person``. Its value comes from the stored row; this step alone sets it, after
the look at the mark under the lock of the source.

**``remove`` uses no settings,** so it is carried out on a row that has the mark. It compares the
digest of the request, or looks that the settings can still not be read when it has none.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from brain.core.operator_request_steps_policy import DONE, NOT_ALLOWED, STOPPED
from brain.core.operator_requests import Request, extend
from brain.operations import onboard_source
from brain.operations.console_actions import Ask
from brain.operations.console_writes import ConsoleWrites
from brain.operations.operator_read import Operator
from brain.operations.read_snapshot import Connection
from brain.operations.request_asking import as_read
from brain.operations.request_body_policy import Refused as RequestRefused
from brain.operations.request_shown_policy import EDIT, REMOVE
from brain.operations.request_steps_policy import PERFORMER, NotBegun, Outcome
from brain.operations.request_steps_setup import carried, still

_SETTINGS = ("settings", "schedule", "reconcile_schedule")


class SourceSteps:
    """Built once per app. Holds no request."""

    def __init__(self, writes: ConsoleWrites) -> None:
        self._writes = writes

    def __repr__(self) -> str:
        return "<SourceSteps>"

    async def edit(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        confirmed = request.needs_person and request.decided_by is not None
        if not confirmed:  # nothing is written for a row that nobody decided
            raise NotBegun(NOT_ALLOWED)

        def prepare(ask: Ask) -> None:
            ask.under_lock = partial(still, request)
            ask.confirmed_by_a_person = confirmed

        body = {key: step[key] for key in _SETTINGS}
        writes = self._writes
        return await carried(writes, operator, request, EDIT, begun, prepare, writes.edit, body)

    async def remove(
        self,
        operator: Operator,
        request: Request,
        step: Mapping[str, Any],
        begun: Callable[[], None],
    ) -> Outcome:
        writes = self._writes
        gone: list[bool] = []

        async def look(conn: Connection) -> None:
            assert request.source_id is not None  # ``carried`` has looked
            try:
                await as_read(conn, request.source_id, request.settings_digest)
            except RequestRefused as error:
                raise onboard_source.Refused(error.code, error.code) from None
            if not await extend(conn, request.number, PERFORMER):  # the source first
                raise onboard_source.Refused(STOPPED, STOPPED)

        async def do(ask: Ask) -> None:
            gone.append(await writes.removed(ask, look))

        outcome = await carried(writes, operator, request, REMOVE, begun, lambda _: None, do)
        if outcome.outcome == DONE and gone == [False]:
            return Outcome(DONE, None, {"credentials_left": True})
        return outcome
