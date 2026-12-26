"""The operator listener's authenticator: one token in a secret file (``docs/work/M13-3.md``).

:class:`OperatorTokenAuthenticator` accepts the token in one file of the secrets directory and
answers with one service caller: by default ``operator_token`` and ``operator``, for the console.
The operator MCP server has a second one, with the file ``operator_mcp_token`` and a name of its own
(``docs/work/M13-15.md`` decision 2). Use them through ``brain.core.identity.authenticate``, which
bounds the wait and gives every failure one answer.

- The file is read for every authentication, after it was asked for, and nothing is cached:
  replacing it rotates the token at the next request, and deleting it locks everyone out.
- It is read in a thread of its own, one read at a time (``brain.core.single_thread``), so a secrets
  volume that hangs holds one thread and no other work of the process, and no other work keeps the
  operator from signing in (``docs/work/M13-7.md`` decision 7). One read serves everybody who was
  waiting for it before it began (``brain.core.shared_read``, ``docs/work/M12-103.md``), so one that
  comes after a rotation never sees the old token, and a flood of requests with any token costs two
  reads at most: the one under way and the next.
- A request waits :data:`read_timeout_seconds` at most, its turn included. One whose read did not
  end in time, or failed, is refused as ``AuthenticationUndecided``: nobody has judged its token,
  and the answer is the same for every token.
- A usable token is 32 to 4 096 characters in the form of a bearer token. Any other content, like
  a file that is missing, refuses every request (spec D5: fail closed).
- The SHA-256 digests of both tokens are compared in constant time, whatever the presented token
  looks like. It is never normalised: case, spaces and Unicode forms count.
- **Two files with one token.** An authenticator of another file than ``operator_token`` reads that
  one too, in the same thread, and refuses every request while both hold the same token: whoever has
  it could sign in to the console with it. It also refuses when it cannot tell, because
  ``operator_token`` is there and cannot be read. A missing one, or one with other content, is no
  token to be equal to. The console's own authenticator does not look at the other file.
- No error, log record or ``repr`` holds a token, its length, its digest or the file's path.

It grants nothing. The caller has access only where the operator check passes: its name is in
``BRAIN_OPERATOR_IDENTITIES`` and an enabled service identity exists. Only the composition root
(``brain.worker``) imports this module, so the caller-facing API and the reading MCP server never
accept a token of it (architecture rule ``operator-token``).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Final

from pydantic import SecretStr

from brain.config import MissingSecret, Settings, read_secret
from brain.core.identity import (
    MAX_CREDENTIAL_LENGTH,
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
)
from brain.core.shared_read import ReadFailed, SharedRead
from brain.core.single_thread import SingleThread

# The names of the files, both in `PLATFORM_SECRET_NAMES`.
OPERATOR_TOKEN_SECRET = "operator_token"
OPERATOR_MCP_TOKEN_SECRET = "operator_mcp_token"
OPERATOR_NAME = "operator"
MIN_TOKEN_LENGTH = 32
# Short: it bounds any caller object that is kept by mistake. A caller is made per request.
CALLER_LIFETIME = timedelta(seconds=60)

# Why the token is not usable: fixed codes for the log. `malformed` covers the length too; `slow`:
# the file, or the one it is compared with, could not be read in time; `same_as_operator`: it is the
# console's token; `operator_unreadable`: whether it is that one cannot be told; `error`: the read
# raised, or its thread could not be started, and the warning has the class name of the exception.
UNAVAILABLE = "unavailable"
MALFORMED = "malformed"
SLOW = "slow"
SAME = "same_as_operator"
NOT_TOLD = "operator_unreadable"
ERROR = "error"
THREAD_NAME = "operator-token"
SECOND_THREAD_NAME = "operator-mcp-token"

# Below the guard's `AUTHENTICATION_TIMEOUT_SECONDS`, which would cancel the call before it could
# say why. Read at call time, so a test can shorten it.
read_timeout_seconds: float = 4.0

_BEARER_FORM = re.compile(r"[A-Za-z0-9._~+/-]+=*")

logger = logging.getLogger(__name__)


def _digest(token: str) -> bytes:
    # `surrogatepass`: a lone surrogate has a digest like any other text, so it is compared too.
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def _usable(token: str) -> bool:
    return (
        MIN_TOKEN_LENGTH <= len(token) <= MAX_CREDENTIAL_LENGTH
        and _BEARER_FORM.fullmatch(token) is not None
    )


def _console(settings: Settings) -> SecretStr:
    return read_secret(OPERATOR_TOKEN_SECRET, settings)


def _mcp(settings: Settings) -> SecretStr:
    return read_secret(OPERATOR_MCP_TOKEN_SECRET, settings)


# One reader for each file, so that every `read_secret` names its secret (rule `platform-secrets`).
_READERS: Final[Mapping[str, Callable[[Settings], SecretStr]]] = MappingProxyType(
    {OPERATOR_TOKEN_SECRET: _console, OPERATOR_MCP_TOKEN_SECRET: _mcp}
)


class OperatorTokenAuthenticator:
    """A ``CallerAuthenticator`` for the token in the file ``secret``, whose caller is ``name``.
    Building it reads nothing.

    The process builds one for each file: it warns once each time the token becomes unusable or the
    reason changes, not once per request."""

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        secret: str = OPERATOR_TOKEN_SECRET,
        name: str = OPERATOR_NAME,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._secret = secret
        self._name = name
        self._stored_token = _READERS[secret]
        self._second = secret != OPERATOR_TOKEN_SECRET  # it must not hold the console's token
        thread = SingleThread(SECOND_THREAD_NAME if self._second else THREAD_NAME)
        self._shared = SharedRead(thread, self._read)
        self._warned: str | None = None  # the reason of the last warning; None while usable

    def __repr__(self) -> str:
        return "<OperatorTokenAuthenticator>"

    async def authenticate(self, credentials: str) -> Caller:
        found = await self._stored()
        if found is None:
            raise AuthenticationUndecided("authentication failed") from None
        stored, problem = found
        self._note(problem)
        if (
            stored is None
            or problem is not None
            or not hmac.compare_digest(_digest(credentials), _digest(stored.get_secret_value()))
        ):
            raise AuthenticationFailed("authentication failed") from None
        return Caller("service", self._name, self._clock() + CALLER_LIFETIME)

    async def _stored(self) -> tuple[SecretStr | None, str | None] | None:
        """What a read gave that began after this was asked; None, with its warning, when there is
        none in time. When the guard's own limit ends the wait first, there is no warning: the event
        loop stood still, which says nothing about the volume."""
        try:
            async with asyncio.timeout(read_timeout_seconds):
                return await self._shared.read()
        except TimeoutError:
            self._note(SLOW)
        except ReadFailed as failed:
            self._note(ERROR, failed.error)
        return None

    def _read(self) -> tuple[SecretStr | None, str | None]:
        """The file's content, and why it is not usable. Runs in a thread. The error names the
        path, so it ends here; the value stays a ``SecretStr``, which asyncio's debug log cannot
        reveal."""
        try:
            stored = self._stored_token(self._settings)
        except MissingSecret:
            return None, UNAVAILABLE
        if not _usable(stored.get_secret_value()):
            return None, MALFORMED
        return stored, self._as_operator(stored) if self._second else None

    def _as_operator(self, stored: SecretStr) -> str | None:
        """Why ``stored`` cannot be used beside the file of the console. ``read_secret`` does not
        tell a file that is missing from one that cannot be read, and here that decides."""
        try:
            other = (self._settings.secrets_dir / OPERATOR_TOKEN_SECRET).read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            return NOT_TOLD
        same = hmac.compare_digest(
            hashlib.sha256(other.removesuffix(b"\n")).digest(), _digest(stored.get_secret_value())
        )
        return SAME if same else None

    def _note(self, problem: str | None, error: str | None = None) -> None:
        if problem is not None and problem != self._warned:
            fields = {"reason": problem}
            if error is not None:
                fields["error"] = error
            if self._second:
                fields["file"] = self._secret
            logger.warning("operator token not usable", extra={"fields": fields})
        self._warned = problem
