"""The operator listener's authenticator: one token in a secret file (``docs/work/M13-3.md``).

:class:`OperatorTokenAuthenticator` accepts the token in ``<secrets_dir>/operator_token`` and
answers with the service caller ``operator``. Use it through ``brain.core.identity.authenticate``,
which bounds the wait and gives every failure one answer.

- The file is read on every authentication and nothing is cached: replacing it rotates the token at
  the next request, and deleting it locks everyone out.
- It is read in a thread of its own, one read at a time (``brain.core.single_thread``), so a secrets
  volume that hangs holds one thread and no other work of the process, and no other work keeps the
  operator from signing in (``docs/work/M13-7.md`` decision 7). Two requests never share a read: one
  that comes after a rotation never sees the old token. A request waits
  :data:`read_timeout_seconds` at most, its turn included, and is then refused. The accepted cost:
  on a slow volume, requests with any token make the operator wait or be refused; none is let in.
- A usable token is 32 to 4 096 characters in the form of a bearer token. Any other content, like
  a file that is missing, refuses every request (spec D5: fail closed).
- The SHA-256 digests of both tokens are compared in constant time, whatever the presented token
  looks like. It is never normalised: case, spaces and Unicode forms count.
- No error, log record or ``repr`` holds a token, its length, its digest or the file's path.

It grants nothing. Being ``operator`` gives access only where the operator check passes: the name
is in ``BRAIN_OPERATOR_IDENTITIES`` and an enabled service identity exists. Only the composition
root (``brain.worker``) imports this module, so the caller-facing API and the MCP server never
accept the token (architecture rule ``operator-token``).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import SecretStr

from brain.config import MissingSecret, Settings, read_secret
from brain.core.identity import MAX_CREDENTIAL_LENGTH, AuthenticationFailed, Caller
from brain.core.single_thread import SingleThread

OPERATOR_TOKEN_SECRET = "operator_token"  # the file's name, in `PLATFORM_SECRET_NAMES`
OPERATOR_NAME = "operator"
MIN_TOKEN_LENGTH = 32
# Short: it bounds any caller object that is kept by mistake. A caller is made per request.
CALLER_LIFETIME = timedelta(seconds=60)

# Why the token is not usable: fixed codes for the log. `malformed` covers the length too; `slow`:
# the file could not be read in time.
UNAVAILABLE = "unavailable"
MALFORMED = "malformed"
SLOW = "slow"
THREAD_NAME = "operator-token"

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


class OperatorTokenAuthenticator:
    """A ``CallerAuthenticator`` for the operator token. Building it reads nothing.

    The process builds one: it warns once each time the token becomes unusable or the reason
    changes, not once per request."""

    def __init__(
        self, settings: Settings, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._thread = SingleThread(THREAD_NAME)
        self._warned: str | None = None  # the reason of the last warning; None while usable

    def __repr__(self) -> str:
        return "<OperatorTokenAuthenticator>"

    async def authenticate(self, credentials: str) -> Caller:
        stored, problem = await self._stored()
        if stored is None:
            problem = problem or UNAVAILABLE
        elif not _usable(stored.get_secret_value()):
            problem = MALFORMED
        self._note(problem)
        if (
            stored is None
            or problem is not None
            or not hmac.compare_digest(_digest(credentials), _digest(stored.get_secret_value()))
        ):
            raise AuthenticationFailed("authentication failed") from None
        return Caller("service", OPERATOR_NAME, self._clock() + CALLER_LIFETIME)

    async def _stored(self) -> tuple[SecretStr | None, str | None]:
        """What this request's own read gives, and ``slow`` when it did not end in time."""
        try:
            async with asyncio.timeout(read_timeout_seconds):
                return await self._thread.run(self._read), None
        except TimeoutError:
            return None, SLOW

    def _read(self) -> SecretStr | None:
        """The file's content, or None. Runs in a thread. The error names the path, so it ends
        here; the value stays a ``SecretStr``, which asyncio's debug log cannot reveal."""
        try:
            return read_secret(OPERATOR_TOKEN_SECRET, self._settings)
        except MissingSecret:
            return None

    def _note(self, problem: str | None) -> None:
        if problem is not None and problem != self._warned:
            logger.warning("operator token not usable", extra={"fields": {"reason": problem}})
        self._warned = problem
