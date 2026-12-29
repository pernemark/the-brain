"""What every writing request of the console shares (``docs/work/M13-6.md`` decisions 6 to 8, 21).

:class:`Ask` is one request that passed the check and whose body was parsed. :class:`Actions` has
its transaction, the comparison of the digest under the row lock, the answer and the log records;
the requests themselves are in ``console_writes``, ``console_sync``, ``console_credentials``,
``console_dry_run`` and ``console_checks``.

An operation gives an :data:`Answer` or raises ``onboard_source.Refused``. The route turns that
into the answer and logs it, once.

**A person's act** (``docs/work/M13-28.md`` decision 1) takes away the mark of settings that nobody
has confirmed: :meth:`Actions.confirmed`, only after :meth:`Actions.same` has compared the digest
and seen that they were shown as such, under that row lock and in that transaction. ``Ask.person``
has no default, so whoever builds one has to say it.

**What is stored** is listed under the row lock, once in a transaction (:meth:`Actions.listed`): the
comparison and the answer have the same listing, so an answer never tells what somebody else has
stored after it (``docs/work/M13-41.md`` decision 3). What stops a source lists nothing there.

The door decides whether one acts: every request of the console is a person's, and none that a tool
of the operator MCP server makes (``docs/work/M13-17.md`` decision 3).

**Records.** ``console write`` after the commit of a write; ``console write not stored`` when a
transaction ended without a commit although onboarding had already written its own audit record.
They hold the action, the door as ``channel``, the source id and a class name, never a name, a
setting or a digest.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Final
from uuid import UUID, uuid4

from brain.config import Settings
from brain.core.catalog import source_confirmation
from brain.core.catalog.sources import Source
from brain.operations import draft_bounds, onboard
from brain.operations.console_answer_calc import Directory, SourceFacts, detail_answer
from brain.operations.console_body_policy import (
    APPROVE,
    CHANGED,
    CREDENTIAL,
    REFERENCES,
    SHOWN,
    SHOWN_STATE,
    STATED,
)
from brain.operations.console_reads import CredentialDirectory, read_source
from brain.operations.console_settings_policy import (
    CONSOLE_PREFIX,
    source_digest,
    stored_settings,
)
from brain.operations.onboard import Shown
from brain.operations.onboard_definition import Definition
from brain.operations.onboard_source import NOT_FOUND, Refused, locked
from brain.operations.operator_access import CONSOLE
from brain.operations.operator_read import Budget, Operator, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.source_state import looked_at, state_of

Answer = tuple[int, dict[str, Any]]
OK: Final = 200

_log = logging.getLogger("brain.operations.console")


def wanted_by(body: Mapping[str, Any]) -> Definition:
    """The source that the body of ``add`` or ``check`` describes."""
    return Definition(
        body["name"],
        body["connector_type"],
        body["settings"],
        body["schedule"],
        body["reconcile_schedule"],
    )


class Ask:
    """One request: who asks for what, and what its records say."""

    def __init__(
        self,
        operator: Operator,
        action: str,
        source_id: UUID | None,
        field: str | None,
        body: dict[str, Any],
        budget: Budget,
        started: float,
        *,
        door: str,
    ) -> None:
        self.operator = operator
        self.door = door
        self.action = action
        self.source_id = source_id
        self.field = field
        self.body = body
        self.budget = budget
        self.started = started  # the event loop's clock when the request passed phase one
        self.audited = False  # onboarding wrote its audit record in the open transaction
        self.listing: Directory | None = None  # of the open transaction, under the row lock
        # Both of a step of a request alone (``request_steps_setup``): what it looks at under the
        # lock, directly after the digest, and the number that its records have.
        self.under_lock: Callable[[Connection, Source], Awaitable[None]] | None = None
        self.number: int | None = None
        # Of the step ``edit`` alone (``request_source_steps``), from the stored row: a person has
        # confirmed exactly these settings for this digest. No person acts all the same.
        self.confirmed_by_a_person = False

    def __repr__(self) -> str:
        return f"<Ask {self.action}>"

    @property
    def person(self) -> bool:
        """A person acts, on settings that this person was shown."""
        return self.door == CONSOLE

    @property
    def id(self) -> UUID:
        if self.source_id is None:
            raise LookupError("the request names no source")
        return self.source_id

    def log(self, level: int, message: str, **fields: object) -> None:
        held: dict[str, object] = {"action": self.action, "channel": self.door, **fields}
        if self.source_id is not None:
            held["source_id"] = str(self.source_id)
        if self.number is not None:
            held["request"] = self.number
        _log.log(level, message, extra={"fields": held})

    def not_stored(self, error: str) -> None:
        """The transaction ended without a commit, or nobody can say that it was committed."""
        if self.audited:
            self.log(logging.WARNING, "console write not stored", error=error)


@dataclass(frozen=True, repr=False)
class Done:
    """What a write's transaction leaves for its answer."""

    changed: bool
    now: datetime
    facts: SourceFacts | None = None
    directory: Directory | None = None  # as listed under the row lock

    def __repr__(self) -> str:
        return "<Done>"


class Actions:
    """What the operations need; built once per app. Holds no caller and no part of a request."""

    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        connector_types: Collection[str],
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
    ) -> None:
        # A function, not the settings: no `repr` of what this object holds shows a path.
        self.settings: Callable[[], Settings] = lambda: settings
        self.settings_named = settings.embeddings_credential_ref
        self.reads = reads
        self.connector_types = connector_types
        self.clock = clock
        self.directory = directory

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    async def unchanged(self, conn: Connection, ask: Ask) -> Source:
        """The live source, its row locked, whose settings are those the operator saw. The digest
        is computed from the locked row and compared before anything else."""
        return await self.same(conn, await locked(conn, ask.id), ask)

    async def listed(self, ask: Ask) -> Directory:
        """What is stored for the source, whose row this transaction holds locked."""
        if ask.listing is None:
            ask.listing = await self.directory.look(ask.id)
        return ask.listing

    async def same(self, conn: Connection, row: Source, ask: Ask) -> Source:
        """The locked row, when its settings are those the operator saw.

        For a person's request that approves, or whose answer renews what the page holds, the
        source is also in the state that the page showed: settings that were changed and changed
        back have the same digest, and the credential that is stored may be for the others, or
        another one than the person was told of (``docs/work/M13-40.md`` decision 3,
        ``docs/work/M13-41.md`` decision 1). Nothing that was entered is approved unseen.

        For settings that nobody has confirmed a person's page has to say that it showed them as
        such: one that is older than its server has the right digest and shows nothing
        (``docs/work/M13-31.md`` decision 3)."""
        ask.listing = None  # another transaction may have had one
        if ask.body["expected_digest"] != source_digest(row):
            raise Refused(CHANGED, CHANGED)
        if ask.under_lock is not None:
            await ask.under_lock(conn, row)
        if ask.person and ask.action in STATED:
            directory = await self.listed(ask)
            entered = [n for n in ask.body.get(REFERENCES, ()) if n.startswith(CONSOLE_PREFIX)]
            if ask.action == CREDENTIAL or (ask.action == APPROVE and entered):
                looked_at(directory, row.id)  # else "changed", which no other look would end
            if ask.body.get(SHOWN_STATE) != await state_of(conn, row, directory):
                raise Refused(CHANGED, CHANGED)
        if ask.person and row.unconfirmed and ask.body.get(SHOWN) is not True:
            raise Refused(CHANGED, CHANGED)
        return row

    @staticmethod
    async def confirmed(conn: Connection, row: Source, ask: Ask) -> None:
        """``row`` came from :meth:`unchanged` in this transaction: when a person asks, this person
        has seen its settings."""
        if ask.person:
            await source_confirmation.confirm(conn, row.id)

    async def stored_new(
        self, conn: Connection, wanted: Definition, ask: Ask, *, recorded: bool = True
    ) -> Shown:
        """Store a new source, switched off. A ``console:`` name holds the source's id, which only
        the row gives: such a source is added with empty settings first. One that no person adds has
        the bounds of a draft. Not ``recorded``: the caller rolls everything back."""
        settings, types = self.settings(), self.connector_types
        stored = stored_settings(wanted.config, uuid4())  # refuses a bad name
        entry = stored != wanted.config
        if not ask.person:
            await draft_bounds.room_for_one(conn)
            await draft_bounds.small_enough(conn, stored)  # every id is as long as another
        first = replace(wanted, config={}) if entry else wanted
        shown = await onboard.add(
            conn, first, settings, types, person=ask.person, recorded=recorded
        )
        if recorded:
            ask.audited, ask.source_id = True, shown.row.id
        if not entry:
            return shown
        known = shown.row.id
        full = replace(wanted, config=stored_settings(wanted.config, known))
        return await onboard.update(
            conn, known, full, settings, types, person=ask.person, recorded=recorded
        )

    async def done(self, conn: Connection, ask: Ask, *, changed: bool = True) -> Done:
        """The facts of the answer, and what is stored, as this transaction leaves them."""
        facts = await read_source(conn, ask.id, settings_named=self.settings_named)
        if facts is None:
            raise LookupError("the source has no row")
        return Done(changed, self.clock(), facts, await self.listed(ask))

    async def write(
        self,
        ask: Ask,
        action: Callable[[Connection], Awaitable[Done]],
        budget: Budget | None = None,
    ) -> Done:
        """``action`` in one transaction, and its record once that is committed."""
        found = await self.reads.write(
            ask.operator, action, budget or ask.budget, failed=ask.not_stored
        )
        if isinstance(found, Refused):
            ask.not_stored("Refused")
            raise found
        ask.log(logging.INFO, "console write", changed=found.changed)
        return found

    async def facts(self, ask: Ask) -> tuple[datetime, SourceFacts]:
        """The source, a removed one too, in a snapshot of its own."""

        async def action(conn: Connection) -> tuple[datetime, SourceFacts | None]:
            found = await read_source(conn, ask.id, settings_named=self.settings_named)
            return self.clock(), found

        now, facts = await self.reads.read_as(ask.operator, action, ask.budget)
        if facts is None:
            raise Refused(NOT_FOUND, NOT_FOUND)
        return now, facts

    async def detail(self, now: datetime, facts: SourceFacts) -> Answer:
        """``DetailAnswer`` of what a snapshot has. The directory is read here: no transaction is
        open any more."""
        directory = await self.directory.read([facts.overview.id])
        return OK, detail_answer(facts, now, directory)

    @staticmethod
    def told(done: Done, *, status: int = OK) -> Answer:
        """``DetailAnswer`` of a write: nothing in it is from after its transaction."""
        if done.facts is None or done.directory is None:
            raise LookupError("the answer has no source")
        return status, detail_answer(done.facts, done.now, done.directory)
