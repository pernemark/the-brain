"""What the console's answers are read from: the catalog, and the credential directory
(``docs/work/M13-5.md`` decisions 11, 13 and 14).

**Catalog.** :func:`read_source` takes a connection the caller owns, so the write API (M13-6) calls
it inside its own transaction. For one state of the catalog the caller supplies one snapshot, or
holds the source row's lock.

**Directory.** :class:`CredentialDirectory` reads the files off the event loop, after the caller's
connection is back in the pool. A directory on a dead mount can block a read for ever, so:

- there is at most one thread at a time, started for one read and gone after it. While a read
  hangs, later requests wait for it on the event loop, not in a queue of a thread pool;
- a request waits at most :data:`directory_timeout_seconds` in all, then answers without the
  directory. One that gave up while waiting leaves nothing behind;
- the thread is a daemon, and nothing waits for it at shutdown: a hung read never keeps the process
  from ending. It only reads names, so ending it in the middle loses nothing. (A pool's thread, the
  loop's default one included, is joined at exit and would hang the shutdown.)
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from uuid import UUID

from brain.config import Settings
from brain.core import source_secrets
from brain.core.catalog import source_overview, sources
from brain.core.source_secrets import Held
from brain.operations.console_answer_calc import RUNS_LIMIT, Directory, SourceFacts
from brain.operations.read_snapshot import Connection

THREAD_NAME = "operator-credential-directory"

# Read at call time, so a test can shorten it.
directory_timeout_seconds: float = 5.0

_log = logging.getLogger("brain.operations.console")

_Found = dict[UUID, Held]


async def read_source(
    conn: Connection, source_id: UUID, *, settings_named: str | None
) -> SourceFacts | None:
    """The source's overview, stored configuration and newest runs; None for an unknown id. A
    removed source is found too."""
    listed = await source_overview.overview(
        conn, settings_named=settings_named, include_removed=True
    )
    overview = next((each for each in listed if each.id == source_id), None)
    stored = None if overview is None else await sources.get(conn, source_id)
    if overview is None or stored is None:
        return None
    runs = await source_overview.recent_runs(conn, source_id, RUNS_LIMIT)
    return SourceFacts(overview, stored.config, runs)


class CredentialDirectory:
    """The app's one way to read ``BRAIN_SOURCE_SECRETS_DIR``. Its ``repr`` shows no path."""

    def __init__(self, settings: Settings) -> None:
        self._configured = settings.source_secrets_dir is not None
        # A function, not the settings: no `repr` of what this object holds shows the path.
        self._held: Callable[[Sequence[UUID]], _Found] = lambda ids: source_secrets.held(
            settings, ids
        )
        self._slot = asyncio.Semaphore(1)

    def __repr__(self) -> str:
        return "<CredentialDirectory>"

    async def read(self, source_ids: Sequence[UUID]) -> Directory:
        """What the directory holds for ``source_ids``, from one listing. Never raises for a
        directory that is unset, unusable or too slow; the last two are logged by class name."""
        if not self._configured:
            return Directory(configured=False, held=None)
        found, error = None, ""
        try:
            async with asyncio.timeout(directory_timeout_seconds):
                found, error = await self._in_thread(source_ids)
        except Exception as exc:
            error = type(exc).__name__
        if found is None:
            _log.warning("credential directory not readable", extra={"fields": {"error": error}})
        return Directory(configured=True, held=found)

    async def _in_thread(self, source_ids: Sequence[UUID]) -> tuple[_Found | None, str]:
        """The result, or None and the class name of the failure. The slot is held until the
        thread ends, also when the request that started it has given up."""
        await self._slot.acquire()
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[tuple[_Found | None, str]] = loop.create_future()

        def finish(found: _Found | None, error: str) -> None:
            self._slot.release()
            if not answer.done():
                answer.set_result((found, error))

        def work() -> None:
            found, error = None, "BaseException"
            try:
                found = self._held(source_ids)
            except Exception as exc:
                error = type(exc).__name__
            finally:
                with suppress(RuntimeError):  # the loop is closed: the process is ending
                    loop.call_soon_threadsafe(finish, found, error)

        try:
            threading.Thread(target=work, name=THREAD_NAME, daemon=True).start()
        except BaseException:
            self._slot.release()
            raise
        return await answer
