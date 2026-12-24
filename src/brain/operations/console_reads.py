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
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from typing import Final
from uuid import UUID

from brain.config import Settings
from brain.core import source_secrets
from brain.core.catalog import source_overview, sources
from brain.core.catalog.source_overview import SourceOverview
from brain.core.secret_refs import Secret
from brain.core.single_thread import SingleThread
from brain.core.source_secrets import Held, Written
from brain.operations.console_answer_calc import RUNS_LIMIT, Directory, SourceFacts
from brain.operations.console_settings_policy import settings_digest
from brain.operations.read_snapshot import Connection

THREAD_NAME = "operator-credential-directory"

# Read at call time, so a test can shorten it.
directory_timeout_seconds: float = 5.0

_log = logging.getLogger("brain.operations.console")

_SETTINGS: Final = "SELECT id, config::text FROM sources"

_Found = dict[UUID, Held]


class UnreadableSettings(Exception):
    """The stored settings of the source asked for cannot be read. Fixed text."""


def note_unreadable(source_ids: Iterable[UUID]) -> None:
    """One warning per source whose settings could not be read for an answer; called once for each
    answer. The id only: the settings stay out."""
    for source_id in source_ids:
        fields = {"source_id": str(source_id)}
        _log.warning("source settings not readable", extra={"fields": fields})


async def read_source(
    conn: Connection, source_id: UUID, *, settings_named: str | None
) -> SourceFacts | None:
    """The source's overview, stored configuration and newest runs; None for an unknown id. A
    removed source is found too. :class:`UnreadableSettings` when its own settings are."""
    listed = await source_overview.overview(
        conn, settings_named=settings_named, include_removed=True
    )
    overview = next((each for each in listed if each.id == source_id), None)
    if overview is not None and overview.unreadable:
        note_unreadable([source_id])
        raise UnreadableSettings("the stored settings of the source cannot be read")
    stored = None if overview is None else await sources.get(conn, source_id)
    if overview is None or stored is None:
        return None
    runs = await source_overview.recent_runs(conn, source_id, RUNS_LIMIT)
    unreadable = tuple(each.id for each in listed if each.unreadable)
    return SourceFacts(overview, stored.config, runs, unreadable)


async def read_digests(conn: Connection, listed: Iterable[SourceOverview]) -> dict[UUID, str]:
    """The ``settings_digest`` of each of the ``listed`` sources whose settings can be read. One
    statement for all; the caller gives the snapshot in which the overview was read, so a state and
    its digest are of one moment (``docs/work/M13-26.md``). The settings come as text and are
    parsed only for a source that the overview could read, so another one does no harm here."""
    readable = {each.id: each for each in listed if not each.unreadable}
    cursor = await conn.execute(_SETTINGS)
    return {
        source_id: settings_digest(
            found.connector_type, json.loads(stored), found.schedule, found.reconcile_schedule
        )
        for source_id, stored in await cursor.fetchall()
        if (found := readable.get(source_id)) is not None
    }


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
        if not self.configured:
            return Directory(configured=False, held=None)
        held: _Found | None = None
        try:
            async with asyncio.timeout(directory_timeout_seconds):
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

    async def put_in_place(self, written: Written, still: Callable[[], bool]) -> bool:
        """The second step; False, and nothing done, when ``still`` says no in the thread, directly
        before the rename."""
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
