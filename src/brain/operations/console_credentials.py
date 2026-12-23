"""Storing a credential the operator typed (``docs/work/M13-6.md`` decision 13).

A file cannot be rolled back, so the order is everything. Each of the two transactions confirms the
operator, locks the source's row, compares the digest and tests that the settings name the field.

1. **An approval for other settings is removed, and that commits first.** A source approved for
   address A was changed to B, B's credential is stored, somebody puts A back: the old approval
   would fit again and the next job would send B's credential to A.
2. The directory is listed, bounded and with no connection held. When that does not work, nothing
   is stored.
3. Under the row lock again: the facts of the answer, the file, the commit.

**No file is written after the lock is gone.** Nothing can stop a thread in a file operation, and
one that ends late could put a file back after a removal. So step 3 runs in a task that this object
keeps. A request whose time is up, or that is cancelled, leaves it alone once the thread has
started; the transaction, its lock and its connection then stay until the thread ends. Before that
the task is cancelled.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from datetime import datetime
from typing import Final

from brain.config import Settings
from brain.core.catalog import secret_bindings
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.sources import Source
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import config_digest, is_current
from brain.core.secret_refs import Secret
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations.console_actions import Actions, Answer, Ask, Done
from brain.operations.console_body_policy import CHANGED, ENTRY_OFF, NO_ENTRY, REFERENCES, VALUE
from brain.operations.console_reads import CredentialDirectory
from brain.operations.onboard_source import INVALID, Refused
from brain.operations.operator_read import Budget, OperatorReads
from brain.operations.read_snapshot import Connection

UNREADABLE: Final = "The directory of the entered credentials cannot be used now. Try again later."
NOT_KNOWN: Final = "The credential may not have been stored. Store it again."
UNREFERENCED: Final = "The settings name no such credential."
# The transaction waits for a file operation, however long that takes.
_KEEP_OPEN: Final = b"SET LOCAL idle_in_transaction_session_timeout = 0"

_log = logging.getLogger("brain.operations.console")


class ConsoleCredentials(Actions):
    def __init__(
        self,
        settings: Settings,
        reads: OperatorReads,
        connector_types: Collection[str],
        clock: Callable[[], datetime],
        directory: CredentialDirectory,
    ) -> None:
        super().__init__(settings, reads, connector_types, clock, directory)
        self._kept: set[asyncio.Task[Done]] = set()

    async def credential(self, ask: Ask) -> Answer:
        value: Secret = ask.body[VALUE]
        await self._drop_other_approval(ask)
        if not (await self.directory.read([ask.id])).readable:
            raise Refused(ENTRY_OFF, UNREADABLE)
        done = await self._store(ask, value)
        return await self.detail(done.now, done.facts)

    async def _named(self, conn: Connection, ask: Ask) -> tuple[Source, str]:
        """The locked row, whose settings are those the operator saw and name the field; and the
        field."""
        row = await self.unchanged(conn, ask)
        field = ask.field or ""
        if source_secret_name(row.id, field) not in referenced_secrets(row.config):
            raise Refused(INVALID, UNREFERENCED, field=REFERENCES)
        return row, field

    async def _approved_for_others(self, conn: Connection, row: Source) -> bool:
        """True when the source has an approval and it is for other settings. No approval at all
        is not one: a first credential is stored before the first approval."""
        binding = await secret_bindings.get(conn, row.id)
        pinned = config_digest(row.connector_type, row.config)
        return binding is not None and not is_current(binding, pinned)

    async def _drop_other_approval(self, ask: Ask) -> None:
        """Step 1."""

        async def action(conn: Connection) -> bool:
            row, _ = await self._named(conn, ask)
            if not self.directory.configured:
                raise Refused(ENTRY_OFF, NO_ENTRY)
            if not await self._approved_for_others(conn, row):
                return False
            return await secret_bindings.unbind(conn, row.id)

        dropped = await self.reads.write(ask.operator, action, ask.budget)
        if isinstance(dropped, Refused):
            raise dropped
        if dropped:  # its own record: the request may still be refused, and this stays
            fields = {"source_id": str(ask.id)}
            _log.info("outdated approval removed", extra={"fields": fields})

    async def _store(self, ask: Ask, value: Secret) -> Done:
        """Step 3, in the kept task; the request waits for it as long as its budget lasts."""
        begun = asyncio.Event()

        async def action(conn: Connection) -> Done:
            row, field = await self._named(conn, ask)
            if await self._approved_for_others(conn, row):
                raise Refused(CHANGED, CHANGED)
            done = await self.done(conn, row.id)
            await conn.execute(_KEEP_OPEN)
            refused = None
            try:
                await self.directory.store(row.id, field, value, begun.set)
            except InvalidInput as error:  # fixed text about the value
                refused = Refused(INVALID, str(error), field=VALUE)
            except Exception:
                refused = Refused(ENTRY_OFF, NOT_KNOWN)
            if refused is not None:
                raise refused
            return done

        task = asyncio.create_task(self.write(ask, action, Budget(None)))
        self._kept.add(task)
        task.add_done_callback(self._ended)
        try:
            async with ask.budget.spend():
                await asyncio.wait({task})  # never cancels the task
        finally:
            if not task.done() and not begun.is_set():
                task.cancel()
        return task.result()

    def _ended(self, task: asyncio.Task[Done]) -> None:
        self._kept.discard(task)
        if not task.cancelled():
            task.exception()  # seen: the event loop does not log it, with its traceback
