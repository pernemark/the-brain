"""What the console's process carries out for an operator who asked for it: ``test``, the
connection test (``docs/work/M13-29.md`` decisions 3 and 4), with ``request_steps_setup`` the
steps that set a source up, and with ``request_source_steps`` and ``request_operator_steps`` the
changes of ``docs/work/M13-25.md``.

The test is the page's test, with the digest of the request, and no person acts in it: it never
takes the mark ``unconfirmed`` away, and ``dry_run`` refuses a row that has it, on the very row
that the connector is built from. Nothing else here compares the settings.

**A test that nobody confirmed gives way** to a request that a person confirmed, as it does to the
page's button; one that a person confirmed gives way to nobody (``docs/work/M13-18.md`` decision 7).

A step **begins** once it has the place for a test and its own transaction is committed. That locks
the source and extends the lease of the request, which says no to a process that hung: then nothing
is done. What stops a step before that leaves it ``not_started``. No connection is held while the
connector works.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from fastapi import HTTPException

from brain.config import Settings
from brain.core.catalog.sources import Source
from brain.core.connector_source import referenced_secrets
from brain.core.operator_request_steps_policy import (
    DONE,
    FAILED,
    INVALID,
    NOT_ALLOWED,
    STOPPED,
    UNAVAILABLE,
    UNKNOWN,
)
from brain.core.operator_requests import Request, confirmed_queued, extend
from brain.core.source_secret_names_policy import field_of
from brain.operations import onboard_source
from brain.operations.console_body_policy import CHANGED, ENTRY_OFF
from brain.operations.console_reads import CredentialDirectory
from brain.operations.console_writes import ConsoleWrites
from brain.operations.dry_run import dry_run
from brain.operations.onboard_source import REMOVED
from brain.operations.operator_read import Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_operator_steps import OperatorSteps
from brain.operations.request_reader_steps import ReaderSteps
from brain.operations.request_reads import locked_source
from brain.operations.request_shown_policy import (
    EDIT,
    IDENTITY_ADD,
    IDENTITY_ENABLE,
    IDENTITY_SET_PRINCIPALS,
    IDENTITY_SET_SOURCES,
    OPERATOR_ADD,
    OPERATOR_DISABLE,
    OPERATOR_ENABLE,
    REINSTATE,
    REMOVE,
    RETIRE,
)
from brain.operations.request_source_steps import SourceSteps
from brain.operations.request_steps_policy import (
    APPROVE,
    CREDENTIALS,
    ENABLE,
    PERFORMER,
    NotBegun,
    Outcome,
)
from brain.operations.request_steps_setup import SetupSteps
from brain.operations.test_place import Busy, GaveWay, Place

_log: Final = logging.getLogger("brain.operations.requests")

TEST_FAILED: Final = "test_failed"
BUSY: Final = "busy"
GAVE_WAY: Final = "gave_way"
_REFUSALS: Final = frozenset({CHANGED, REMOVED, INVALID})


Begun = Callable[[], None]
"""Called when the step begins."""
Do = Callable[[Operator, Request, Mapping[str, Any], Begun], Awaitable[Outcome]]


class RequestSteps:
    """Built once per app. Holds no request."""

    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        directory: CredentialDirectory,
        place: Place,
        writes: ConsoleWrites,
    ) -> None:
        # A function, not the settings: no `repr` of what this object holds shows a path.
        self._settings: Callable[[], Settings] = lambda: settings
        self._reads = reads
        self._directory = directory
        self._place = place
        setup = SetupSteps(writes)
        source, about = SourceSteps(writes), OperatorSteps(reads)
        reading = ReaderSteps(reads)
        self.actions: Mapping[str, Do] = {
            CREDENTIALS: setup.credentials,
            APPROVE: setup.approve,
            "test": self._test,
            ENABLE: setup.enable,
            EDIT: source.edit,
            REMOVE: source.remove,
            RETIRE: about.retire,
            REINSTATE: about.reinstate,
            OPERATOR_ADD: about.add,
            OPERATOR_ENABLE: about.enable,
            OPERATOR_DISABLE: about.disable,
            IDENTITY_ADD: reading.add,
            IDENTITY_ENABLE: reading.enable,
            IDENTITY_SET_SOURCES: reading.set_sources,
            IDENTITY_SET_PRINCIPALS: reading.set_principals,
        }

    def __repr__(self) -> str:
        return "<RequestSteps>"

    def wake(self) -> None:
        """A person may have confirmed a request: a test that nobody confirmed looks now."""
        self._place.look()

    async def _confirmed_waits(self, operator: Operator) -> bool:
        """Whether a confirmed request waits. No answer of the database is no yes."""
        try:
            return await self._reads.read_as(
                operator, lambda conn: confirmed_queued(conn, PERFORMER)
            )
        except Exception as error:  # what it says is not known, so the class name alone
            fields = {"event": "look_failed", "error": type(error).__name__}
            _log.warning("operator request", extra={"fields": fields})
            return False

    async def _test(
        self, operator: Operator, request: Request, step: Mapping[str, Any], begun: Begun
    ) -> Outcome:
        at_work = False

        def begins() -> None:
            nonlocal at_work
            at_work = True
            begun()

        async def work() -> Outcome:
            return await self._tested(operator, request, step, begins)

        try:
            outcome: Outcome = await (
                self._place.for_confirmed(work)
                if request.needs_person
                else self._place.for_request(work, lambda: self._confirmed_waits(operator))
            )
        except Busy:
            raise NotBegun(BUSY) from None
        except GaveWay:
            if not at_work:
                raise NotBegun(GAVE_WAY) from None
            return Outcome(FAILED, GAVE_WAY)
        return outcome

    async def _tested(
        self, operator: Operator, request: Request, step: Mapping[str, Any], begun: Begun
    ) -> Outcome:
        source = await self._still_ours(operator, request)
        if isinstance(source, Outcome):
            return source
        begun()
        entered = any(field_of(name, source.id) for name in referenced_secrets(source.config))
        listed = self._directory.configured and entered
        if listed and not (await self._directory.read([source.id])).readable:
            return Outcome(FAILED, ENTRY_OFF)
        try:
            report = await dry_run(
                self._reads.connections,
                self._settings(),
                source.id,
                sample=step["sample"],
                timeout_seconds=step["timeout_seconds"],
                expected_digest=request.settings_digest or "",  # never none: that compares nothing
                threads=self._place.threads,
            )
        except onboard_source.Refused as refused:
            return Outcome(FAILED, refused.code if refused.code in _REFUSALS else INVALID)
        if report.passed:
            return Outcome(DONE, None, report.as_dict())
        return Outcome(FAILED, TEST_FAILED, report.as_dict())

    async def _still_ours(self, operator: Operator, request: Request) -> Source | Outcome:
        """The source of the request, which is there, with the request's lease extended after the
        lock of its row; the outcome when the database gave no answer. :class:`NotBegun` when
        nothing may be done."""
        source_id = request.source_id
        assert source_id is not None  # the loop has looked: a test is about a source

        async def action(conn: Connection) -> Source | None:
            row, _ = await locked_source(conn, source_id)  # its digest is compared in ``dry_run``
            return row if await extend(conn, request.number, PERFORMER) else None

        try:
            found = await self._reads.write(operator, action, self._reads.budget())
        except HTTPException as error:
            if error.status_code == 403:
                raise NotBegun(NOT_ALLOWED) from None
            return Outcome(UNKNOWN, UNAVAILABLE)  # nobody knows whether it was committed
        if isinstance(found, onboard_source.Refused):
            raise NotBegun(found.code if found.code in _REFUSALS else INVALID)
        if found is None:
            raise NotBegun(STOPPED)
        return found
