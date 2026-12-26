"""Storing a credential the operator typed (``docs/work/M13-6.md`` decision 13).

A file cannot be rolled back, so the order is everything. Each of the two transactions confirms the
operator, locks the source's row, compares the digest and tests that the settings name the field.

1. **An approval for other settings is removed, and that commits first.** With it goes the mark of
   settings that nobody has confirmed (``docs/work/M13-28.md`` decision 1). A source approved for
   address A was changed to B, B's credential is stored, somebody puts A back: the old approval
   would fit again and the next job would send B's credential to A.
2. The directory is listed, bounded and with no connection held. When that does not work, nothing
   is stored.
3. Under the row lock again: the facts of the answer, the file, the commit. The state that was
   shown is compared both times, with what is stored listed under the lock
   (``docs/work/M13-41.md`` decision 3). The answer has the time of the file that was written.

**No file is written after the lock is gone.** Nothing can stop a thread in a file operation, and
one that ends late could put a file back after a removal. So step 3 runs in a task that this object
keeps. A request whose time is up, or that is cancelled, leaves it alone once the thread has
started; the transaction, its lock and its connection then stay until the thread ends. Before that
the task is cancelled. The cancellation reaches the action some turns of the event loop later
(``brain.core.own_task``), so the request notes that it has given up, and no thread starts then.

**The lock can go first**, with the database session, while the volume hangs
(``docs/work/M12-62.md``). Two rules keep the credential from an address it was not typed for:

- the file is put in place in two steps. The value is written and synced under a temporary name.
  Then the connection that holds the lock is asked, and only when it answers, and at most a second
  after it was asked, is the file renamed. Otherwise the temporary file is removed;
- for a hang in the rename itself this object remembers the source from the moment the task is
  made until its last file operation has ended, and ``ConsoleWrites`` refuses an edit and an
  approval of it. It forgets the source before the commit: an edit that waited for the lock of an
  ordinary store goes on.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import datetime
from typing import Final
from uuid import UUID

from brain.config import Settings
from brain.core.catalog import secret_bindings
from brain.core.catalog.errors import InvalidInput
from brain.core.catalog.sources import Source
from brain.core.connector_source import referenced_secrets
from brain.core.secret_binding_policy import config_digest, is_current
from brain.core.secret_refs import Secret
from brain.core.source_secret_names_policy import source_secret_name
from brain.core.source_secrets import Written
from brain.operations.console_actions import Actions, Answer, Ask, Done
from brain.operations.console_body_policy import CHANGED, ENTRY_OFF, NO_ENTRY, REFERENCES, VALUE
from brain.operations.console_reads import CredentialDirectory
from brain.operations.onboard_source import INVALID, Refused
from brain.operations.operator_read import Budget, OperatorReads
from brain.operations.read_snapshot import Connection
from brain.operations.source_state import UNREADABLE as UNREADABLE
from brain.operations.source_state import looked_at

NOT_KNOWN: Final = "The credential may not have been stored. Store it again."
UNREFERENCED: Final = "The settings name no such credential."
# The transaction waits for a file operation, however long that takes.
_KEEP_OPEN: Final = b"SET LOCAL idle_in_transaction_session_timeout = 0"
# Asked of the session that holds the row lock: it answers only while its transaction is open.
_STILL_LOCKED: Final = b"SELECT 1"
# How long ago it may have been asked when the rename has its turn, and how often it is asked. The
# answer can be held up on its way, and another source's operation can hold the one thread.
ANSWER_SECONDS: Final = 1.0
ANSWERS: Final = 3

_log = logging.getLogger("brain.operations.console")


class AnswersTooOld(Exception):
    """The rename never had its turn soon enough after a question. Fixed text."""


def _fresh() -> Callable[[], bool]:
    """Says, from any thread, whether this call was at most ``ANSWER_SECONDS`` ago."""
    asked = time.monotonic()
    return lambda: time.monotonic() - asked <= ANSWER_SECONDS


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
        self._under_way: dict[object, UUID] = {}  # one entry for each store

    def under_way(self, source_id: UUID) -> bool:
        """True while a store of the source may still put a file in place, or remove one."""
        return source_id in self._under_way.values()

    async def credential(self, ask: Ask) -> Answer:
        value: Secret = ask.body[VALUE]
        await self._drop_other_approval(ask)
        if not (await self.directory.read([ask.id])).readable:
            raise Refused(ENTRY_OFF, UNREADABLE)
        done = await self._store(ask, value)
        return self.told(done)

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
            await self.confirmed(conn, row, ask)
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
        given_up = False

        def begin() -> None:
            if given_up:
                raise asyncio.CancelledError
            begun.set()

        async def action(conn: Connection) -> Done:
            try:
                return await self._file(conn, ask, value, begin)
            finally:  # nothing of this store reaches the directory any more; the lock is still held
                self._under_way.pop(begun, None)

        self._under_way[begun] = ask.id
        task = asyncio.create_task(self.write(ask, action, Budget(None)))
        self._kept.add(task)
        task.add_done_callback(self._ended)
        task.add_done_callback(lambda _: self._under_way.pop(begun, None))  # it never got there
        try:
            async with ask.budget.spend():
                await asyncio.wait({task})  # never cancels the task
        finally:
            if not task.done() and not begun.is_set():
                given_up = True
                task.cancel()
        return task.result()

    async def _file(
        self, conn: Connection, ask: Ask, value: Secret, begun: Callable[[], None]
    ) -> Done:
        """The facts of the answer, and then the file, all under the row lock."""
        row, field = await self._named(conn, ask)
        if await self._approved_for_others(conn, row):
            raise Refused(CHANGED, CHANGED)
        done = await self.done(conn, ask)
        directory = await self.listed(ask)
        looked_at(directory, row.id)
        await conn.execute(_KEEP_OPEN)
        refused = None
        try:
            written = await self.directory.write(row.id, field, value, begun)
            stored = directory.with_stored(row.id, field, await self._put(conn, written))
            done = replace(done, directory=stored)
        except InvalidInput as error:  # fixed text about the value
            refused = Refused(INVALID, str(error), field=VALUE)
        except Exception:
            refused = Refused(ENTRY_OFF, NOT_KNOWN)
        if refused is not None:
            raise refused
        return done

    async def _put(self, conn: Connection, written: Written) -> int:
        """Put the file in place while ``conn`` still holds the lock, and give its time; or remove
        it and raise."""
        try:
            for _ in range(ANSWERS):
                still = _fresh()  # before it is sent: nobody knows when the server answered
                await conn.execute(_STILL_LOCKED)
                time_of_it = await self.directory.put_in_place(written, still)
                if time_of_it is not None:
                    return time_of_it
            raise AnswersTooOld("each answer was too old when the file could be renamed")
        except Exception:
            await self.directory.drop(written)
            raise

    def _ended(self, task: asyncio.Task[Done]) -> None:
        self._kept.discard(task)
        if not task.cancelled():
            task.exception()  # seen: the event loop does not log it, with its traceback
