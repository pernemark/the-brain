"""The connection test of the console: the dry run of M12-8, bounded for a web request
(``docs/work/M13-6.md`` decision 20).

- When the settings name an entered credential, its directory is listed first, off the event loop
  and bounded. When that does not work, no connector is called. A volume that hangs after that, or
  that of the operator's files, holds one thread of ``SecretThreads``; the connector is then
  called without the credential.
- Only the settings the operator saw are tested: the dry run compares the digest with the very row
  that it builds the connector from (``docs/work/M13-26.md`` decision 3). The listing above comes
  before that, so its refusal can come ahead of ``changed``.
- A person who tests settings that nobody has confirmed confirms them: the mark goes in a
  transaction of its own, for the digest that the person sent, before the dry run loads the row
  and builds a connector (``docs/work/M13-28.md`` decision 1).
- One test at a time in the process (``test_place``); another one of a person meanwhile is the
  fixed 503 at once. One that a client asked for gives way, and is over before this one begins.
- The request waits :data:`wait_seconds` in all. A test that has not ended by then is cancelled
  and keeps the place until it has ended.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any

from brain.config import Settings
from brain.core.catalog.source_overview import REMOVED as IS_REMOVED
from brain.operations import operator_access
from brain.operations.console_actions import OK, Actions, Answer, Ask, Done
from brain.operations.console_answer_calc import SourceFacts, shown_time
from brain.operations.console_body_policy import ENTRY_OFF
from brain.operations.console_credentials import UNREADABLE
from brain.operations.console_reads import CredentialDirectory
from brain.operations.console_writes import entered
from brain.operations.dry_run import dry_run
from brain.operations.onboard_source import REMOVED, Refused
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.test_place import Place, PlaceTaken

# Counted from the start of the request; the page waits 150. Read at call time, so a test can
# shorten it.
wait_seconds: float = 135.0


class ConsoleTest(Actions):
    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        connector_types: Collection[str],
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
        place: Place,
    ) -> None:
        super().__init__(settings, reads, connector_types, clock, directory)
        self._place = place

    async def test(self, ask: Ask) -> Answer:
        _, facts = await self.facts(ask)
        if facts.overview.state == IS_REMOVED:
            raise Refused(REMOVED, REMOVED)
        try:
            report = await self._place.for_person(
                lambda: self._report(ask, facts), ask.started + wait_seconds
            )
        except PlaceTaken:
            failed = "TestRunning"
        except TimeoutError:
            failed = "TimeoutError"
        else:
            return OK, {"now": shown_time(self.clock()), "report": report}
        raise operator_access.unavailable(failed)

    async def _report(self, ask: Ask, facts: SourceFacts) -> dict[str, Any]:
        listed = self.directory.configured and entered(facts)
        if listed and not (await self.directory.read([ask.id])).readable:
            raise Refused(ENTRY_OFF, UNREADABLE)
        if facts.overview.unconfirmed and ask.person:  # a source never gets the mark later
            await self.write(ask, lambda conn: self._confirm(conn, ask))
        report = await dry_run(
            self.reads.connections,
            self.settings(),
            ask.id,
            expected_digest=ask.body["expected_digest"],
            threads=self._place.threads,
        )
        return report.as_dict()

    async def _confirm(self, conn: Connection, ask: Ask) -> Done:
        await self.confirmed(conn, await self.unchanged(conn, ask), ask)
        return Done(True, self.clock())
