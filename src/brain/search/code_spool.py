"""The requests to the Zoekt indexer, as files in its spool (``docs/work/M08-5.md`` decision 3).

``<name>.<snapshot>.tar`` asks for an archive to be indexed, ``<name>.delete`` for a repository's
shards to be removed. A request is written as a dot file, which the indexer ignores, synced, and
renamed into place; first every other pending request of that repository is deleted, so at most one
is pending. A caller holds the source's code lock (``index_locks.code_lock``).

Every failure is ``SpoolFailed``. File names hold a source id and a repository number only.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Final
from uuid import UUID

from brain.search import zoekt_query_policy as query
from brain.search.search_errors import SpoolFailed

_MODE: Final = 0o640
_REQUEST: Final = re.compile(rf"({query.NAME.pattern})(?:\.{query.SNAPSHOT}\.tar|\.delete)")


@contextlib.contextmanager
def _guarded() -> Iterator[None]:
    try:
        yield
    except OSError:
        raise SpoolFailed from None


class Draft:
    """A request being written. Leaving the context of :meth:`Spool.draft` removes it unless it
    was published."""

    def __init__(self, spool: Path, name: str) -> None:
        self._spool = spool
        self._name = name
        self._path = spool / f".{name}.{secrets.token_hex(8)}.tmp"
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        self.file: BinaryIO = open(os.open(self._path, flags, _MODE), "w+b")  # noqa: SIM115

    def __repr__(self) -> str:
        return "<Draft>"

    async def sync(self) -> None:
        """Put what was written on disk, with its mode, whatever the umask."""
        with _guarded():
            self.file.flush()
            os.fchmod(self.file.fileno(), _MODE)
            await asyncio.to_thread(os.fsync, self.file.fileno())

    def publish(self, suffix: str) -> None:
        """Rename the synced draft to ``<name>.<suffix>`` once no other request of the repository
        is pending."""
        target = f"{self._name}.{suffix}"
        if _REQUEST.fullmatch(target) is None:
            raise ValueError("a spool request name is not valid")
        with _guarded():
            _clear(self._spool, self._name)
            os.rename(self._path, self._spool / target)

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.file.close()
        with contextlib.suppress(OSError):  # after publish there is no draft
            os.unlink(self._path)


def _clear(spool: Path, name: str) -> None:
    for entry in os.listdir(spool):
        found = _REQUEST.fullmatch(entry)
        if found is not None and found[1] == name:
            with contextlib.suppress(FileNotFoundError):  # the indexer took it
                os.unlink(spool / entry)


class Spool:
    """The spool directory."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def __repr__(self) -> str:
        return "<Spool>"

    @contextlib.contextmanager
    def draft(self, name: str) -> Iterator[Draft]:
        """A new request of the repository ``name``; an ``OSError`` inside is ``SpoolFailed``."""
        with _guarded():
            made = Draft(self._directory, name)
            try:
                yield made
            finally:
                made.close()

    def clear(self, name: str) -> None:
        """Delete every pending request of the repository ``name``."""
        with _guarded():
            _clear(self._directory, name)

    def pending(self, source_id: UUID) -> dict[str, frozenset[str]]:
        """By mirror key, the requests seen for the source's repositories that have one:
        ``<snapshot>.tar`` or ``delete``. Drafts an earlier holder of this source left behind are
        deleted before the requests are listed: a holder that lost its lock has then either
        renamed its draft, and the request is seen, or finds no draft to rename."""
        found: dict[str, frozenset[str]] = {}
        with _guarded():
            for entry in os.listdir(self._directory):
                if entry.startswith(f".brain-{source_id}-r") and entry.endswith(".tmp"):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(self._directory / entry)
            for entry in os.listdir(self._directory):
                request = _REQUEST.fullmatch(entry)
                parsed = None if request is None else query.parse_name(request[1])
                if request is not None and parsed is not None and parsed[0] == source_id:
                    asked = entry.removeprefix(f"{request[1]}.")
                    found[parsed[1]] = found.get(parsed[1], frozenset()) | {asked}
        return found
