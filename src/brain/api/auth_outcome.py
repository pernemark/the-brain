"""The outcome of one authentication, for operators only (M12-10 decisions 5 and 6).

One fixed label per request that reached the authenticator step, out of :data:`OUTCOMES`:

- ``ok``: the guard returned a ``Caller`` and phase one went on.
- ``no_credentials``: the ``Authorization`` header is missing, repeated or not ``Bearer <token>``,
  or the guard refused the token before calling the adapter (its length).
- ``rejected``: the adapter raised ``AuthenticationFailed`` (or a subclass, but see
  ``undecided``), or returned an exact,
  valid ``Caller`` that the guard refused as expired. ``brain.api.run_identity`` also records
  ``rejected`` for a ``user`` caller whose identity is not a ``DirectoryIdentity`` and for a
  caller kind that is neither ``service`` nor ``user``.
- ``error``: the adapter raised any other exception, or returned something that is not an exact,
  valid ``Caller``.
- ``undecided``: the adapter raised exactly ``AuthenticationUndecided``: nobody has judged the
  credentials.
- ``timeout``: the guard's deadline passed before the adapter answered, an adapter that swallowed
  the cancellation and answered late included.
- ``unconfigured``: no authenticator is configured.

It is observed by an :class:`Observer`, built for one call and handed to
``brain.core.identity.authenticate`` in place of the adapter. The observer returns the adapter's
result object unchanged and re-raises the adapter's exception unchanged, every ``BaseException``
(``CancelledError`` included). It records only the outcome class, never the credential, the
result or the exception, and nothing of it outlives the request. Lateness is read from the task's
own cancellation count: the guard's deadline cancels the task, so a count that rose during the
adapter call means the answer, whatever it was, came after the deadline (or during a
cancellation, which then propagates and records no outcome).

The outcome goes to one ``authentication`` log record and the counter
``brain_api_authentications_total`` only. An answer tells two classes apart and no more:
``undecided`` and ``timeout`` give the fixed 503, every other outcome but ``ok`` the same 401,
byte for byte (``docs/work/M10-19.md`` decision 5).

Two side channels are not equalised. **Time**: an authentication takes as long as the adapter
takes, which differs by outcome.
**Failure tokens**: ``rejected`` keeps the client's reserved failure token and ``error``,
``undecided`` and ``timeout`` give it back (``brain.api.rate_limiter``), so a caller that spends
known ``no_credentials`` requests up to the 429 can learn whether one probe was ``rejected`` or
``error``: an oracle on the adapter's own classification. An adapter must therefore raise
``AuthenticationFailed`` for every refusal it can attribute to the credential (a token that does not
parse included), and keep ``error`` for its own infrastructure failures.
"""

from __future__ import annotations

import asyncio
from typing import Final

from brain.core.identity import (
    AuthenticationFailed,
    AuthenticationUndecided,
    Caller,
    CallerAuthenticator,
)

OK: Final = "ok"
NO_CREDENTIALS: Final = "no_credentials"
REJECTED: Final = "rejected"
ERROR: Final = "error"
TIMEOUT: Final = "timeout"
UNDECIDED: Final = "undecided"
UNCONFIGURED: Final = "unconfigured"
OUTCOMES: Final = frozenset({OK, NO_CREDENTIALS, REJECTED, ERROR, TIMEOUT, UNDECIDED, UNCONFIGURED})


def _cancelling() -> int:
    task = asyncio.current_task()
    return 0 if task is None else task.cancelling()


def _returned(result: object) -> str:
    """The outcome of an answer the guard refused: ``rejected`` for an exact, valid ``Caller``
    (it can only have been refused as expired), ``error`` for anything else."""
    if type(result) is not Caller:
        return ERROR
    try:
        Caller(result.kind, result.identity, result.expires_at)
    except Exception:
        return ERROR
    return REJECTED


class Observer:
    """Wraps one adapter for one call and notes the class of what it did. Holds no credential."""

    def __init__(self, adapter: CallerAuthenticator) -> None:
        self._adapter = adapter
        self._called = False
        self._late = False
        self._seen = ERROR

    def __repr__(self) -> str:
        return "<Observer>"

    async def authenticate(self, credentials: str) -> Caller:
        before = _cancelling()
        self._called = True
        try:
            result = await self._adapter.authenticate(credentials)
        except AuthenticationFailed as failed:
            # The exact class, as the guard reads it.
            self._note(before, UNDECIDED if type(failed) is AuthenticationUndecided else REJECTED)
            raise
        except BaseException:
            self._note(before, ERROR)
            raise
        self._note(before, _returned(result))
        return result

    def _note(self, before: int, seen: str) -> None:
        self._seen = seen
        self._late = _cancelling() > before

    def outcome(self) -> str:
        """The outcome of a call the guard refused (when it returned a ``Caller``, it is ``ok``)."""
        if not self._called:
            return NO_CREDENTIALS
        if self._late:
            return TIMEOUT
        return self._seen
