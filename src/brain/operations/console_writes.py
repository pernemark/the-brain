"""The console's writes of the catalog: add, edit, approve, switch, sync and remove
(``docs/work/M13-6.md`` decisions 9 to 11 and 15 to 19).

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

from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final
from uuid import UUID, uuid4

from brain.config import Settings
from brain.core import jobs
from brain.core.catalog import secret_bindings, source_removal
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.source_overview import REMOVED as IS_REMOVED
from brain.core.catalog.sources import Source
from brain.core.connector_errors import RateLimited
from brain.core.connector_source import referenced_secrets
from brain.core.scheduler import SYNC as SYNC_JOB
from brain.core.secret_binding_policy import binding_state, config_digest, effective_names
from brain.core.source_secret_names_policy import field_of
from brain.operations import onboard
from brain.operations.console_actions import OK, Actions, Answer, Ask, Done
from brain.operations.console_answer_calc import (
    MISSING,
    NOT_NEEDED,
    READY,
    UNAPPROVED,
    Directory,
    SourceFacts,
    credential_state,
    shown_time,
)
from brain.operations.console_body_policy import NOT_ON, REFERENCES
from brain.operations.console_reads import CredentialDirectory
from brain.operations.console_settings_policy import stored_name, stored_settings
from brain.operations.onboard_definition import Definition, check_shape
from brain.operations.onboard_source import NOT_FOUND, NOT_READY, REMOVED, Refused, locked
from brain.operations.operator_read import OperatorReads
from brain.operations.read_snapshot import Connection

ADDED: Final = 201
QUEUED: Final = 202
_WAITING: Final = (
    "SELECT EXISTS (SELECT 1 FROM jobs WHERE kind = %(kind)s AND payload->>'source_id' = %(id)s"
    " AND state IN ('queued', 'failed') AND (run_after <= %(now)s"
    " OR (state = 'failed' AND last_error = %(limited)s AND updated_at >= %(changed)s)))"
)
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
            raise StoreUnderWay("a credential of the source is still being stored")
        return self.same(row, ask)

    async def add(self, ask: Ask) -> Answer:
        """Store a new source, switched off. A ``console:`` name holds the source's id, which
        only the row gives: such a source is added with empty settings first."""
        body = ask.body
        wanted = Definition(
            body["name"],
            body["connector_type"],
            body["settings"],
            body["schedule"],
            body["reconcile_schedule"],
        )
        settings = self.settings()

        async def action(conn: Connection) -> Done:
            check_shape(wanted)
            entry = stored_settings(wanted.config, uuid4()) != wanted.config  # refuses a bad name
            first = replace(wanted, config={}) if entry else wanted
            row = (await onboard.add(conn, first, settings, self.connector_types)).row
            ask.audited, ask.source_id = True, row.id
            if entry:
                full = replace(wanted, config=stored_settings(wanted.config, row.id))
                await onboard.update(conn, row.id, full, settings, self.connector_types)
            return await self.done(conn, row.id)

        done = await self.write(ask, action)
        return await self.detail(done.now, done.facts, status=ADDED)

    async def edit(self, ask: Ask) -> Answer:
        """Replace the settings and both schedules; the switch stays as it is."""
        body = ask.body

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
            full = replace(given, config=stored_settings(given.config, row.id))
            await onboard.update(conn, row.id, full, self.settings(), self.connector_types)
            ask.audited = True
            return await self.done(conn, row.id)

        done = await self.write(ask, action)
        return await self.detail(done.now, done.facts)

    async def approve(self, ask: Ask) -> Answer:
        """Bind exactly the given names to the settings the operator saw. What a binding pins is
        computed from the locked row, never taken from the request."""

        async def action(conn: Connection) -> Done:
            row = await self._settled(conn, ask)
            names = [
                stored_name(name, row.id, REFERENCES, REFERENCES) for name in ask.body[REFERENCES]
            ]
            pinned = config_digest(row.connector_type, row.config)
            try:
                await onboard.bind(
                    conn, row.id, names, expected_digest=pinned, settings=self.settings()
                )
            except Refused as error:  # about the names: nothing else is left to refuse
                raise Refused(error.code, str(error), field=REFERENCES) from None
            ask.audited = True
            return await self.done(conn, row.id)

        done = await self.write(ask, action)
        return await self.detail(done.now, done.facts)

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
        name is stored and approved. A source that is on is compared too, and then stays on,
        whatever its approval says."""
        _, facts = await self.facts(ask)
        if facts.overview.state == IS_REMOVED:
            raise Refused(REMOVED, REMOVED)
        directory = Directory(configured=self.directory.configured, held=None)
        if entered(facts):
            directory = await self.directory.read([ask.id])

        async def action(conn: Connection) -> Done:
            row = await self.unchanged(conn, ask)
            if row.enabled:
                return await self.done(conn, row.id, changed=False)
            state = await self._credentials(conn, row, directory)
            if state not in (READY, NOT_NEEDED):
                raise Refused(NOT_READY, _NOT_READY_TEXTS.get(state, _OUTDATED_TEXT))
            await onboard.enable(conn, row.id, self.settings())
            ask.audited = True
            return await self.done(conn, row.id)

        done = await self.write(ask, action)
        return await self.detail(done.now, done.facts)

    async def disable(self, ask: Ask) -> Answer:
        async def action(conn: Connection) -> Done:
            ask.audited = await onboard.disable(conn, ask.id)
            return Done(ask.audited, self.clock())

        await self.write(ask, action)
        ask.budget = self.reads.budget()
        return await self.detail(*await self.facts(ask))

    async def sync(self, ask: Ask) -> Answer:
        """Queue a sync unless one waits. The row lock keeps two requests from both queueing."""

        async def action(conn: Connection) -> Done:
            row = await locked(conn, ask.id)
            if not row.enabled:
                raise Refused(NOT_ON, NOT_ON)
            now = self.clock()
            waiting = await self._waits(conn, row, now)
            if not waiting:
                payload = {"source_id": str(row.id)}  # the scheduler's own form
                key = f"{SYNC_JOB}:{row.id}:console:{uuid4()}"
                await jobs.enqueue(conn, SYNC_JOB, payload, key, clock=lambda: now)
            return Done(not waiting, now)

        done = await self.write(ask, action)
        return QUEUED, {"now": shown_time(done.now), "queued": done.changed}

    @staticmethod
    async def _waits(conn: Connection, source: Source, now: datetime) -> bool:
        """True when a sync of the locked source will start as soon as a worker is free, or waits
        for the end of the source's rate limit (``docs/work/M05-21.md`` decision 3). One that runs,
        or that waits for a later retry after another error, does not count.

        A wait after a limit does not count either once the operator has changed the source, or
        approved it again, after that failure: a new setting or credential may have a budget of its
        own. That compares two clocks: the change is stamped by the database, the failure by the
        worker. With the worker's clock ahead, a change made within the skew after the failure is
        not seen, and approving once more after that time helps. With it behind, a change made just
        before the failure counts as later, and one sync too many is queued, which meets the same
        limit. Neither shows anything to anyone.
        """
        bound = await secret_bindings.bound_at(conn, source.id)
        given = {
            "kind": SYNC_JOB,
            "id": str(source.id),
            "now": now,
            "limited": RateLimited.__name__,
            "changed": source.updated_at if bound is None else max(source.updated_at, bound),
        }
        cursor = await conn.execute(_WAITING, given)
        row = await cursor.fetchone()
        return row is not None and row[0] is True

    async def remove(self, ask: Ask) -> Answer:
        """Remove the source for good, then its files, also when it was removed before: the files
        go only after the commit, since nothing can bring them back."""

        async def action(conn: Connection) -> Done:
            try:
                changed = await source_removal.remove(conn, ask.id)
            except InvalidInput:  # there is no such source: nothing else is refused
                raise Refused(NOT_FOUND, NOT_FOUND) from None
            return Done(changed, self.clock())

        await self.write(ask, action)
        gone = await self.directory.remove(ask.id)
        ask.budget = self.reads.budget()
        _, answer = await self.detail(*await self.facts(ask))
        source: dict[str, Any] = answer["source"]
        source["credentials_left"] = not gone  # the removal's own word, not a later listing's
        return OK, answer
