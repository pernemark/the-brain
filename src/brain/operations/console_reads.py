"""What the console's answers are read from: the catalog, and the credential directory
(``docs/work/M13-5.md`` decisions 11, 13 and 14).

**Catalog.** :func:`read_source` takes a connection the caller owns, so the write API (M13-6) calls
it inside its own transaction. For one state of the catalog the caller supplies one snapshot, or
holds the source row's lock. A source whose stored settings cannot be read has no detail: it is
logged and raises here, and every other source is answered (``docs/work/M13-7.md`` decision 12).

**Directory.** :class:`CredentialDirectory` works in the directory off the event loop, for the
write API too (``docs/work/M13-6.md`` decision 14; ``brain.core.single_thread``). A directory on a
dead mount can block an operation for ever, so:

- there is at most one thread at a time, started for one operation and gone after it. While one
  hangs, later requests wait for it on the event loop, not in a queue of a thread pool. So a
  removal of files always runs after an earlier store has ended;
- a request waits at most :data:`directory_timeout_seconds` in all for a listing or a removal of
  files, then goes on without the result. One that gave up while waiting leaves nothing behind.
  Under a row lock it is :data:`locked_timeout_seconds` (``docs/work/M13-41.md`` decision 3).
  A store has no bound here: its caller, which holds a row lock, waits until the thread has ended.
  It takes two threads, one after the other, and other work can come in between
  (``docs/work/M12-62.md`` decision 1);
- the thread is a daemon, and nothing waits for it at shutdown: a hung operation never keeps the
  process from ending. A listing loses nothing then, and what a store or a removal leaves is
  removed by the next removal. (A pool's thread, the loop's default one included, is joined at
  exit and would hang the shutdown.)
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from uuid import UUID

from brain.config import Settings
from brain.core import source_secrets
from brain.core.catalog import source_overview
from brain.core.secret_refs import Secret
from brain.core.single_thread import SingleThread
from brain.core.source_secrets import Held, Written
from brain.operations import credential_uses
from brain.operations.console_answer_calc import RUNS_LIMIT, Directory, SourceFacts
from brain.operations.console_settings_policy import readable
from brain.operations.read_snapshot import Connection

THREAD_NAME = "operator-credential-directory"

# Read at call time, so a test can shorten it.
directory_timeout_seconds: float = 5.0
locked_timeout_seconds: float = 1.0

_log = logging.getLogger("brain.operations.console")

_Found = dict[UUID, Held]


class UnreadableSettings(Exception):
    """The stored settings of the source asked for cannot be read. Fixed text."""


def note_unreadable(source_id: UUID) -> None:
    """The warning for a source whose settings could not be read for an answer, once for each
    answer. The id only: the settings stay out."""
    fields = {"source_id": str(source_id)}
    _log.warning("source settings not readable", extra={"fields": fields})


async def read_source(
    conn: Connection, source_id: UUID, *, settings_named: str | None
) -> SourceFacts | None:
    """The source's overview, stored configuration and newest runs; None for an unknown id. A
    removed source is found too. :class:`UnreadableSettings` when its own settings are, those that
    are nested too deeply too. The
    configuration is that of the overview's one reading of the row. Of the other sources only what
    ``review`` needs is read (``credential_uses``; ``docs/work/M13-28.md`` decision 6)."""
    found = await source_overview.overview(
        conn,
        settings_named=settings_named,
        include_removed=True,
        source_id=source_id,
        derive=lambda _type, config, _schedule, _reconcile: readable(config),
    )
    if not found:
        return None
    (overview,) = found
    if overview.unreadable:
        note_unreadable(source_id)
        raise UnreadableSettings("the stored settings of the source cannot be read")
    review = await credential_uses.review(
        conn, source_id, overview.connector_type, overview.derived
    )
    runs = await source_overview.recent_runs(conn, source_id, RUNS_LIMIT)
    return SourceFacts(overview, overview.derived, review, runs)


class CredentialDirectory:
    """The app's one way into ``BRAIN_SOURCE_SECRETS_DIR``. Its ``repr`` shows no path."""

    def __init__(self, settings: Settings) -> None:
        self.configured = settings.source_secrets_dir is not None
        # A function, not the settings: no `repr` of what this object holds shows the path.
        self._settings: Callable[[], Settings] = lambda: settings
        self._thread = SingleThread(THREAD_NAME)

    def __repr__(self) -> str:
        return "<CredentialDirectory>"

    async def read(self, source_ids: Sequence[UUID]) -> Directory:
        """What the directory holds for ``source_ids``, from one listing. Never raises for a
        directory that is unset, unusable or too slow; the last two are logged by class name."""
        return await self._listed(source_ids, directory_timeout_seconds)

    async def look(self, source_id: UUID) -> Directory:
        """The same for a source whose row the caller holds locked: no store of it can be under way,
        so this is what is stored until that transaction ends. A volume that hangs holds the row for
        a second at the most, and then nobody can tell what is stored."""
        return await self._listed([source_id], locked_timeout_seconds)

    async def _listed(self, source_ids: Sequence[UUID], seconds: float) -> Directory:
        if not self.configured:
            return Directory(configured=False, held=None)
        held: _Found | None = None
        try:
            async with asyncio.timeout(seconds):
                held = await self._thread.run(
                    lambda: source_secrets.held(self._settings(), source_ids)
                )
        except Exception as exc:
            fields = {"error": type(exc).__name__}
            _log.warning("credential directory not readable", extra={"fields": fields})
        return Directory(configured=True, held=held)

    async def remove(self, source_id: UUID) -> bool:
        """Remove the source's files; True when nothing is left, which only a removal that
        returned normally proves. Without a configured directory there is no such file."""
        if not self.configured:
            return True
        try:
            async with asyncio.timeout(directory_timeout_seconds):
                await self._thread.run(
                    lambda: source_secrets.delete_all(self._settings(), source_id)
                )
        except Exception as exc:
            fields = {"error": type(exc).__name__, "source_id": str(source_id)}
            _log.warning("source credentials not removed", extra={"fields": fields})
            return False
        return True

    async def write(
        self, source_id: UUID, field: str, value: Secret, begun: Callable[[], None]
    ) -> Written:
        """The first step of a store: the value in its temporary file, not in place; raises as
        ``source_secrets.store``. ``begun`` is called once the slot is held, just before the thread
        starts: from then on this must not be cancelled, since nothing can stop the thread."""
        return await self._thread.run(
            lambda: source_secrets.store(self._settings(), source_id, field, value, False), begun
        )

    async def put_in_place(self, written: Written, still: Callable[[], bool]) -> int | None:
        """The second step, which gives the time of the file; None, and nothing done, when
        ``still`` says no in the thread, directly before the rename."""
        return await self._thread.run(
            lambda: source_secrets.put_in_place(self._settings(), written, still)
        )

    async def drop(self, written: Written) -> None:
        """Instead of the second step. Never raises: what is left is no credential to any reader,
        and the next removal of the source's files takes it."""
        try:
            await self._thread.run(lambda: source_secrets.drop(self._settings(), written))
        except Exception as exc:
            fields = {"error": type(exc).__name__, "source_id": str(written.source_id)}
            _log.warning("temporary credential file not removed", extra={"fields": fields})
