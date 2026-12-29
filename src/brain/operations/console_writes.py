"""The console's writes of the catalog: add, edit, approve, switch and remove
(``docs/work/M13-6.md`` decisions 9 to 11 and 15 to 19). ``sync`` is in ``console_sync``.

Each is one transaction at READ COMMITTED (``Actions.write``) around the functions of onboarding
and the catalog, which work in the caller's transaction. Every change of a source holds its row
lock from before the first comparison until the commit.

``disable`` and ``remove`` are the emergency stop. They commit first and read the answer in a
snapshot of its own, so an error of the overview, which reads every source, cannot undo them. They
read no settings, so a source whose stored settings cannot be read is switched off and removed too;
its answer is then the 503 of a detail that cannot be read (``docs/work/M13-7.md`` decision 12).

An edit and an approval are refused while this process still stores a credential of the source and
its lock is gone all the same (``docs/work/M12-62.md`` decisions 2 to 4). Nothing else is.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final
from uuid import UUID

from brain.config import Settings
from brain.core.catalog import secret_bindings, source_removal
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.source_overview import SourceState, states
from brain.core.catalog.sources import Source
from brain.core.connector_source import referenced_secrets
from brain.core.operator_request_stop import Ended
from brain.core.secret_binding_policy import binding_state, config_digest, effective_names
from brain.core.source_secret_names_policy import field_of
from brain.operations import draft_bounds, onboard, onboard_stop
from brain.operations.console_actions import OK, Actions, Answer, Ask, Done, wanted_by
from brain.operations.console_answer_calc import (
    MISSING,
    NOT_NEEDED,
    READY,
    UNAPPROVED,
    Directory,
    SourceFacts,
    credential_state,
    stopped_answer,
)
from brain.operations.console_body_policy import REFERENCES, SHOWN_STATE
from brain.operations.console_edit_policy import PersonNeeded, settings_to_write
from brain.operations.console_reads import CredentialDirectory
from brain.operations.console_settings_policy import stored_name, stored_settings
from brain.operations.draft_name_policy import check_new_name
from brain.operations.onboard_definition import Definition, check_shape
from brain.operations.onboard_source import NOT_FOUND, NOT_READY, Refused, locked
from brain.operations.operator_access import unavailable
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.request_answer_calc import request_answer
from brain.operations.request_asking import Changed, ask_for_edit
from brain.operations.request_body_policy import Refused as RequestRefused
from brain.operations.request_writes import note

ADDED: Final = 201
ACCEPTED: Final = 202
_NOT_READY_TEXTS: Final[Mapping[str, str]] = MappingProxyType(
    {
        MISSING: "A credential that the settings name is not stored, or cannot be checked now.",
        UNAPPROVED: "The credentials are not approved for this source.",
    }
)
_OUTDATED_TEXT: Final = "The approval is for other settings: approve the current ones."


def entered(facts: SourceFacts) -> bool:
    """True when the settings reference a credential that is entered in the console."""
    source = facts.overview
    return any(field_of(name, source.id) is not None for name in source.secret_names)


class StoreUnderWay(Exception):
    """A credential of the source is still being stored. Fixed text; the answer is the 503."""


class ConsoleWrites(Actions):
    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        connector_types: Collection[str],
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
        under_way: Callable[[UUID], bool],
    ) -> None:
        super().__init__(settings, reads, connector_types, clock, directory)
        self.under_way = under_way

    async def _settled(self, conn: Connection, ask: Ask) -> Source:
        """:meth:`unchanged`, for a source of which no credential is being stored. The look comes
        under the lock: a store made after it finds the lock taken, and then other settings."""
        row = await locked(conn, ask.id)
        if self.under_way(row.id):
            if ask.under_lock is not None:  # a step of a request: nothing is done, and it says so
                raise Refused(NOT_READY, "a credential of the source is still being stored")
            raise StoreUnderWay("a credential of the source is still being stored")
        return await self.same(conn, row, ask)

    async def add(self, ask: Ask) -> Answer:
        """Store a new source, switched off. One that no person adds is ``unconfirmed``, and has
        the bounds of a draft."""
        wanted = wanted_by(ask.body)

        async def action(conn: Connection) -> Done:
            check_shape(wanted)
            if not ask.person:
                check_new_name(wanted.name)
            await self.stored_new(conn, wanted, ask)
            return await self.done(conn, ask)

        done = await self.write(ask, action)
        return self.told(done, status=ADDED)

    async def edit(self, ask: Ask) -> Answer:
        """Replace the settings and both schedules; the switch stays as it is. Without a person
        other settings only while nobody has confirmed those of the locked row, and an edit that
        changes nothing writes nothing: else a client that repeats itself would make every page
        that is open an old one (``docs/work/M13-40.md`` decision 3). Where a person has confirmed
        them, a client's edit is asked for in this transaction: 202 (``M13-25.md`` decision 2)."""
        body = ask.body
        asked: list[Changed] = []
        refused: list[RequestRefused] = []

        async def action(conn: Connection) -> Done:
            row = await self._settled(conn, ask)
            given = Definition(
                row.name,
                row.connector_type,
                body["settings"],
                body["schedule"],
                body["reconcile_schedule"],
            )
            check_shape(given)
            wanted = stored_settings(given.config, row.id)
            try:
                other = settings_to_write(
                    row.connector_type,
                    row.config,
                    wanted,
                    unconfirmed=row.unconfirmed,
                    person=ask.person,
                    confirmed=ask.confirmed_by_a_person,
                )
            except PersonNeeded:
                try:
                    full = replace(given, config=wanted)
                    asked.append(await ask_for_edit(self, conn, ask, row, full))
                except RequestRefused as error:  # rolls back, and keeps what it says
                    refused.append(error)
                    raise Refused(error.code, error.code) from None
                return Done(False, self.clock())
            if not ask.person:
                if other is not None:
                    await draft_bounds.small_enough(conn, other)
                elif (given.schedule, given.reconcile_schedule) == (
                    row.schedule,
                    row.reconcile_schedule,
                ):
                    return await self.done(conn, ask, changed=False)
            full = replace(given, config=row.config if other is None else other)
            await onboard.update(
                conn, row.id, full, self.settings(), self.connector_types, person=ask.person
            )
            ask.audited = True
            return await self.done(conn, ask)

        try:
            done = await self.write(ask, action)
        except Refused:
            if refused:
                raise refused[0] from None
            raise
        if not asked:
            return self.told(done)
        note("asked", asked[0][0], ask.operator.name)
        return ACCEPTED, request_answer(*asked[0])

    async def approve(self, ask: Ask) -> Answer:
        """Bind exactly the given names to the settings the operator saw. What a binding pins is
        computed from the locked row, never taken from the request."""

        async def action(conn: Connection) -> Done:
            row = await self._settled(conn, ask)
            names = (
                # A step of a request: the names are those of the locked row, never ones that
                # were stored with the request.
                sorted(referenced_secrets(row.config))
                if ask.under_lock is not None
                else [stored_name(n, row.id, REFERENCES, REFERENCES) for n in ask.body[REFERENCES]]
            )
            pinned = config_digest(row.connector_type, row.config)
            try:
                await onboard.bind(
                    conn,
                    row.id,
                    names,
                    expected_digest=pinned,
                    expected_state=ask.body.get(SHOWN_STATE) if ask.person else None,
                    look=lambda _: self.listed(ask),
                    settings=self.settings(),
                    person=ask.person,
                )
            except Refused as error:  # about the names: nothing else is left to refuse
                raise Refused(error.code, str(error), field=REFERENCES) from None
            ask.audited = True
            return await self.done(conn, ask)

        done = await self.write(ask, action)
        return self.told(done)

    async def _credentials(self, conn: Connection, row: Source, directory: Directory) -> str:
        """The credential state of the locked row, by the rule of the answers."""
        names = referenced_secrets(row.config)
        binding = await secret_bindings.get(conn, row.id)
        pinned = config_digest(row.connector_type, row.config)
        effective = effective_names(names, binding, pinned, self.settings_named)
        state = binding_state(names, binding, pinned, effective)
        return credential_state(names, row.id, directory.fields(row.id), state)

    async def enable(self, ask: Ask) -> Answer:
        """Switch the source on with the settings the operator saw, only while every credential they
        name is stored and approved, by a look at the files under the row lock. A source that is
        on is compared too, and then stays on, whatever its approval says."""

        async def action(conn: Connection) -> Done:
            row = await self.unchanged(conn, ask)
            if row.enabled:
                await self.confirmed(conn, row, ask)
                return await self.done(conn, ask, changed=False)
            state = await self._credentials(conn, row, await self.listed(ask))
            if state not in (READY, NOT_NEEDED):
                raise Refused(NOT_READY, _NOT_READY_TEXTS.get(state, _OUTDATED_TEXT))
            pinned = config_digest(row.connector_type, row.config)
            await onboard.enable(
                conn, row.id, self.settings(), person=ask.person, expected_digest=pinned
            )
            ask.audited = True
            return await self.done(conn, ask)

        done = await self.write(ask, action)
        return self.told(done)

    async def disable(self, ask: Ask) -> Answer:
        """Switch the source off. A client is told so and no more: what it could make the console
        work out for the whole answer, again and again, would hold back a person's own stop. It ends
        the requests that would switch it on, and says so when it could not."""
        stopped: list[SourceState] = []
        ended: list[Ended] = []

        async def action(conn: Connection) -> Done:
            found = await onboard_stop.disable(conn, ask.id, ask.budget.left)
            ask.audited = found.changed
            ended.append(found.requests)
            if not ask.person:
                stopped.extend(await states(conn, source_id=ask.id))
            return Done(ask.audited, self.clock())

        done = await self.write(ask, action)
        ended[0].record()
        if ended[0].error is not None:
            raise unavailable(ended[0].error)
        if not ask.person:
            return OK, stopped_answer(done.now, stopped[0])
        ask.budget = self.reads.budget()
        return await self.detail(*await self.facts(ask))

    async def remove(self, ask: Ask) -> Answer:
        """Remove the source for good, then its files, also when it was removed before: the files
        go only after the commit, since nothing can bring them back."""
        gone = await self.removed(ask)
        ask.budget = self.reads.budget()
        _, answer = await self.detail(*await self.facts(ask))
        source: dict[str, Any] = answer["source"]
        source["credentials_left"] = not gone  # the removal's own word, not a later listing's
        return OK, answer

    async def removed(
        self, ask: Ask, look: Callable[[Connection], Awaitable[None]] | None = None
    ) -> bool:
        """The removal without its answer; False when files of the source are left. ``look`` is
        what a step of a request looks at first in the same transaction, the digest among it."""

        async def action(conn: Connection) -> Done:
            if look is not None:
                await look(conn)
            try:
                changed = await source_removal.remove(conn, ask.id)
            except InvalidInput:  # there is no such source: nothing else is refused
                raise Refused(NOT_FOUND, NOT_FOUND) from None
            return Done(changed, self.clock())

        await self.write(ask, action)
        return await self.directory.remove(ask.id)
