"""Reading the credentials of a source ahead (``docs/work/M12-66.md``).

A file on a dead mount can block whoever reads it for ever. So the files are read off the event
loop, for a limited time, before the connector gets its ``Source``, and the connector's reader
answers from memory. Which names a source may read stays with ``secret_refs.file_secret_reader``:
only the reader it built is asked here, and only for the names of its scope.

The values live as long as the reader. Nothing reaches them but its ``read``: no ``repr``, log
record, error or frame of a traceback shows one, and no log record or error shows a name.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from uuid import UUID

from brain.core.connector_errors import SecretUnavailable
from brain.core.secret_refs import UNREADABLE, Secret, SecretNotBound, SecretReader
from brain.core.single_thread import SingleThread
from brain.core.source_secret_names_policy import is_reserved

logger = logging.getLogger(__name__)

# For all names of a source, the wait for a thread included. Read at call time.
read_seconds: float = 5.0


class SecretThreads:
    """The two threads that read the files of source credentials, one for each directory. Whatever
    makes the jobs keeps one pair for all of them, so a directory that hangs holds one thread and no
    more. A dead ``BRAIN_SOURCE_SECRETS_DIR`` does not touch the other one; a dead
    ``BRAIN_SECRETS_DIR`` reaches both, since every entered credential is read only after the two
    were compared (``source_secret_dir``)."""

    def __init__(self) -> None:
        self.placed = SingleThread("source-secrets-placed")
        self.entered = SingleThread("source-secrets-entered")


class _Held(dict[str, Secret]):
    """Values by name. The ``repr`` shows neither."""

    def __repr__(self) -> str:
        return "<held secrets>"


def _read_all(read: Callable[[str], str], names: frozenset[str]) -> _Held:
    """In a thread: the names of one directory that can be read. An error is dropped here, with the
    name and the bytes it may hold."""
    held = _Held()
    for name in names:
        with suppress(Exception):
            held[name] = Secret(read(name))
    return held


async def read_ahead(reader: SecretReader, source_id: UUID, threads: SecretThreads) -> SecretReader:
    """``reader``, a scoped one, with every name it allows read now: what it returns answers from
    memory, with the same refusals. A name that could not be read is an error only when it is asked
    for. Each directory has :data:`read_seconds`; when they are over, none of its names is readable,
    and what its thread still brings is dropped. A reader without a name starts no thread."""
    names = reader._allowed or frozenset()
    if not names:
        return reader
    held = _Held()
    missed: list[tuple[int, str]] = []

    async def of(thread: SingleThread, asked: frozenset[str]) -> None:
        try:
            async with asyncio.timeout(read_seconds):
                held.update(await thread.run(lambda: _read_all(reader._read, asked)))
        except Exception as error:
            missed.append((len(asked), type(error).__name__))

    entered = frozenset(name for name in names if is_reserved(name))
    parts = ((threads.placed, names - entered), (threads.entered, entered))
    await asyncio.gather(*(of(thread, asked) for thread, asked in parts if asked))
    if missed:
        fields = {
            "source_id": str(source_id),
            "unread": sum(count for count, _ in missed),
            "error": missed[0][1],
        }
        logger.warning("source secrets not read", extra={"fields": fields})

    def read(name: str) -> str:
        if type(name) is not str or name not in names:
            raise SecretNotBound()
        if name not in held:
            raise SecretUnavailable(UNREADABLE)
        return held[name].reveal()

    return SecretReader(read, names, refusal=reader._refusal)
