"""What the console's answers are read from: the catalog, and the credential directory
(``docs/work/M13-5.md`` decisions 11, 13 and 14).

**Catalog.** :func:`read_source` takes a connection the caller owns, so the write API (M13-6) calls
it inside its own transaction. For one state of the catalog the caller supplies one snapshot, or
holds the source row's lock.

**Directory.** :class:`CredentialDirectory` works in the directory off the event loop, for the
write API too (``docs/work/M13-6.md`` decision 14). A directory on a dead mount can block an
operation for ever, so:

- there is at most one thread at a time, started for one operation and gone after it. While one
  hangs, later requests wait for it on the event loop, not in a queue of a thread pool. So a
  removal of files always runs after an earlier store has ended;
- a request waits at most :data:`directory_timeout_seconds` in all for a listing or a removal of
  files, then goes on without the result. One that gave up while waiting leaves nothing behind.
  A store has no bound here: its caller holds a row lock until the thread has ended;
- the thread is a daemon, and nothing waits for it at shutdown: a hung operation never keeps the
  process from ending. A listing loses nothing then, and what a store or a removal leaves is
  removed by the next removal. (A pool's thread, the loop's default one included, is joined at
  exit and would hang the shutdown.)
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
from brain.core.secret_refs import Secret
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
    """The app's one way into ``BRAIN_SOURCE_SECRETS_DIR``. Its ``repr`` shows no path."""

    def __init__(self, settings: Settings) -> None:
        self.configured = settings.source_secrets_dir is not None
        # A function, not the settings: no `repr` of what this object holds shows the path.
        self._settings: Callable[[], Settings] = lambda: settings
        self._slot = asyncio.Semaphore(1)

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
                held = await self._in_thread(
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
                await self._in_thread(
                    lambda: source_secrets.delete_all(self._settings(), source_id)
                )
        except Exception as exc:
            fields = {"error": type(exc).__name__, "source_id": str(source_id)}
            _log.warning("source credentials not removed", extra={"fields": fields})
            return False
        return True

    async def store(
        self, source_id: UUID, field: str, value: Secret, begun: Callable[[], None]
    ) -> None:
        """Store the credential; raises as ``source_secrets.store``. ``begun`` is called once the
        slot is held, just before the thread starts: from then on this must not be cancelled,
        since nothing can stop the thread."""
        await self._in_thread(
            lambda: source_secrets.store(self._settings(), source_id, field, value), begun
        )

    async def _in_thread[T](
        self, work: Callable[[], T], begun: Callable[[], None] = lambda: None
    ) -> T:
        """What ``work`` gives or raises, from a thread of its own. The slot is held until the
        thread ends, also when the request that started it has given up."""
        await self._slot.acquire()
        loop = asyncio.get_running_loop()
        answer: asyncio.Future[T] = loop.create_future()

        def finish(result: tuple[T] | None, error: BaseException | None) -> None:
            self._slot.release()
            if answer.done():
                return
            if result is not None:
                answer.set_result(result[0])
            else:
                answer.set_exception(error or RuntimeError())

        def run() -> None:
            result, error = None, None
            try:
                result = (work(),)
            except Exception as exc:
                error = exc.with_traceback(None)  # its frames hold the credential
            finally:
                with suppress(RuntimeError):  # the loop is closed: the process is ending
                    loop.call_soon_threadsafe(finish, result, error)

        try:
            begun()
            threading.Thread(target=run, name=THREAD_NAME, daemon=True).start()
        except BaseException:
            self._slot.release()
            raise
        return await answer
