"""The authenticator of the callers of the read API and of the reading MCP server
(``docs/work/M10-19.md``).

The file ``caller_tokens`` of the secrets directory names service identities, one a line: the
SHA-256 of the identity's token as 64 lower-case hexadecimal digits, one space, and the name of the
identity to the end of the line. Empty lines and lines that begin with ``#`` are allowed. It holds
no token, so whoever reads it can sign in as nobody.

- The whole file counts for nothing, and everybody is refused, when it is missing or cannot be
  read, holds no entry, is over :data:`MAX_FILE_BYTES` or :data:`MAX_ENTRIES`, is not UTF-8, or
  has one line that is malformed, a name twice or a digest twice (spec D5: fail closed).
- It is read for every authentication, after it was asked for, and nothing is cached, in a thread
  of its own, one read at a time; one read serves everybody who was waiting for it before it began
  (``brain.core.shared_read``), so a flood costs two reads at most.
- A request waits :data:`read_timeout_seconds` at most, its turn included. One whose read did not
  end in time, or failed, is refused as ``AuthenticationUndecided``: nobody has judged its token,
  and the answer is the same for every token that has the form of one.
- A presented token must have the form of a usable one (``brain.core.token_form``). Its digest is
  compared with every entry in constant time, without an early end.
- One warning each time the file becomes unusable or the reason changes, with a fixed code. No log
  record, error or ``repr`` holds a name, a token, a digest, a line or a path.

It grants nothing: the run loads the identity by its name, and an unknown or disabled one is
refused there. Only the processes that serve callers (``brain.api``, ``brain.mcp``) import this
module (architecture rule ``caller-tokens``).
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final, NamedTuple

from brain.config import Settings
from brain.core.identity import AuthenticationFailed, AuthenticationUndecided, Caller
from brain.core.principals import is_name
from brain.core.shared_read import ReadFailed, SharedRead
from brain.core.single_thread import SingleThread
from brain.core.token_form import CALLER_LIFETIME, digest, usable

# The name of the file, in `PLATFORM_SECRET_NAMES`.
CALLER_TOKENS_SECRET: Final = "caller_tokens"
MAX_FILE_BYTES: Final = 64 * 1024
MAX_ENTRIES: Final = 256
THREAD_NAME: Final = "caller-tokens"

# Why the file is not usable: fixed codes for the log. `slow`: it could not be read in time;
# `error`: the read raised, or its thread could not be started.
UNAVAILABLE: Final = "unavailable"
EMPTY: Final = "empty"
TOO_LARGE: Final = "too_large"
MALFORMED: Final = "malformed"
DUPLICATE: Final = "duplicate"
SLOW: Final = "slow"
ERROR: Final = "error"

# Below the guard's `AUTHENTICATION_TIMEOUT_SECONDS`, which would cancel the call before it could
# say why. Read at call time, so a test can shorten it.
read_timeout_seconds: float = 4.0

_DIGEST = re.compile(r"[0-9a-f]{64}")

logger = logging.getLogger(__name__)


class _Table(NamedTuple):
    """What one read gave: the entries, or why there are none. ``repr`` shows neither: asyncio's
    debug log shows the results of futures."""

    entries: tuple[tuple[bytes, str], ...]
    problem: str | None

    def __repr__(self) -> str:
        return "<Table>"


def _refused(problem: str) -> _Table:
    return _Table((), problem)


def parse(content: bytes) -> _Table:
    """The entries of the file's ``content``, all of them or none."""
    if len(content) > MAX_FILE_BYTES:
        return _refused(TOO_LARGE)
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        return _refused(MALFORMED)
    entries: list[tuple[bytes, str]] = []
    digests: set[str] = set()
    names: set[str] = set()
    for line in text.split("\n"):
        if not line or line.startswith("#"):
            continue
        stored, space, name = line.partition(" ")
        if not space or _DIGEST.fullmatch(stored) is None or not is_name(name):
            return _refused(MALFORMED)
        if stored in digests or name in names:
            return _refused(DUPLICATE)
        if len(entries) == MAX_ENTRIES:
            return _refused(TOO_LARGE)
        digests.add(stored)
        names.add(name)
        entries.append((bytes.fromhex(stored), name))
    return _Table(tuple(entries), None) if entries else _refused(EMPTY)


class CallerTokenAuthenticator:
    """A ``CallerAuthenticator`` for the tokens whose digests are in the file ``caller_tokens``.
    Building it reads nothing. The process builds one."""

    def __init__(
        self, settings: Settings, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._path = settings.secrets_dir / CALLER_TOKENS_SECRET
        self._clock = clock
        self._shared = SharedRead(SingleThread(THREAD_NAME), self._read)
        self._warned: str | None = None  # the reason of the last warning; None while usable

    def __repr__(self) -> str:
        return "<CallerTokenAuthenticator>"

    async def authenticate(self, credentials: str) -> Caller:
        # Before the read: a token without the form is refused whatever the file holds.
        if not usable(credentials):
            raise AuthenticationFailed("authentication failed")
        table = await self._table()
        if table is None:
            raise AuthenticationUndecided("authentication failed")
        self._note(table.problem)
        presented = digest(credentials)
        found: str | None = None
        for stored, name in table.entries:  # every one, also after a match
            if hmac.compare_digest(presented, stored):
                found = name
        if found is None:
            raise AuthenticationFailed("authentication failed")
        return Caller("service", found, self._clock() + CALLER_LIFETIME)

    async def _table(self) -> _Table | None:
        """What a read gave that began after this was asked; None, with its warning, when there is
        none in time."""
        try:
            async with asyncio.timeout(read_timeout_seconds):
                return await self._shared.read()
        except TimeoutError:
            self._note(SLOW)
        except ReadFailed:
            self._note(ERROR)
        return None

    def _read(self) -> _Table:
        """Runs in a thread. An error of the file names its path, so it ends here."""
        try:
            with self._path.open("rb") as file:
                content = file.read(MAX_FILE_BYTES + 1)
        except OSError:
            return _refused(UNAVAILABLE)
        return parse(content)

    def _note(self, problem: str | None) -> None:
        if problem is not None and problem != self._warned:
            logger.warning("caller tokens not usable", extra={"fields": {"reason": problem}})
        self._warned = problem
