"""Identity adapters (spec 5 "Principals" and "Read API", D7, ADR 0003 rule 5).

Two external services sit behind adapters defined here, with in-memory fakes in
``brain.testing.fake_identity``; deployment supplies the real ones:

- :class:`MappingProvider` turns a directory identity into principals. Any failure raises
  :class:`MappingUnavailable`: there is no partial result and no default set. An identity the
  directory does not know maps to the empty set (an empty entitlement, ``brain.permissions``).
  A provider never normalises a principal id (case, Unicode form, compatibility forms such as
  fullwidth letters, whitespace) to make it match: a mapped principal matches evidence only by
  exact equality of the parsed value. Each namespace belongs to one connector type, so a group
  that grants access in two source systems maps to one principal in each namespace, and ids carry
  the scope that makes them unique across instances of a type (``brain.core.principals``).
- :class:`CallerAuthenticator` turns presented credentials into a :class:`Caller` or raises
  :class:`AuthenticationFailed`. Credentials are compared in constant time (``hmac.compare_digest``
  on a digest), never with ``==`` or a lookup keyed by the presented value.

The core uses adapters only through :func:`map_principals` and :func:`authenticate`, which fail
closed whatever the adapter does: any exception, a time-out or a malformed result becomes
:class:`MappingUnavailable` or :class:`AuthenticationFailed`, and an expired caller is refused.
An answer that arrives after the deadline is refused even when the adapter swallows the
cancellation and returns a value: the guard asks the timeout itself (``expired()``), not only
whether ``TimeoutError`` was raised. The guard cannot bound the wait of an adapter that swallows
the cancellation and never returns; no answer is used then either.

A ``BaseException`` that is not an ``Exception`` is decided by
:func:`brain.core.guard_exceptions.propagates`, asked only after the guard's own time-out context
has exited: cancellation and interpreter exits propagate unchanged, and anything else (a custom
subclass, ``GeneratorExit``, a group) gets the guard's fixed answer unless the surrounding task is
being cancelled. So ``close()`` on a guard coroutine suspended in the adapter raises the guard's
error instead of closing quietly; nothing in the core closes one that way. On Python 3.12,
``asyncio.timeout`` turns only a ``CancelledError`` of exactly that class into ``TimeoutError``: a
real ``CancelledError`` subclass an adapter raises after the guard's own time-out fired propagates
as a cancellation, by intent (cancellation is never swallowed, and no answer is used).
Nothing here decides what a subject may see. Error messages are fixed text: they never carry an
identity, a principal or a credential.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from brain.core import guard_exceptions
from brain.core.principals import (
    RESERVED_NAMESPACES,
    InvalidPrincipal,
    Principal,
    SubjectKind,
    own_principal,
)
from brain.core.utc_times import to_utc

MAPPING_TIMEOUT_SECONDS = 5.0
AUTHENTICATION_TIMEOUT_SECONDS = 5.0
MAX_CREDENTIAL_LENGTH = 4096


class IdentityError(Exception):
    """Base of identity errors. Messages are fixed text."""


class MappingUnavailable(IdentityError):
    """The mapping provider failed: no principals are known, so nothing is granted."""


class AuthenticationFailed(IdentityError):
    """The credentials do not authenticate a caller. One message for every reason."""


class AuthenticationUndecided(AuthenticationFailed):
    """A refusal like the other, with the same message, but nobody has judged the credentials: what
    they are compared with could not be read, or the guard's own time was up. An authenticator may
    raise exactly this class (``docs/work/M12-103.md`` decision 2). Whoever does not tell it apart
    refuses as he does with :class:`AuthenticationFailed`."""


@dataclass(frozen=True)
class DirectoryIdentity:
    """A user as the directory knows them. ``identity`` is a valid ``user:id/<identity>`` id."""

    identity: str

    def __post_init__(self) -> None:
        own_principal("user", self.identity)  # raises InvalidPrincipal, fixed text

    def __repr__(self) -> str:
        return "<DirectoryIdentity>"


@dataclass(frozen=True)
class Caller:
    """An authenticated caller: a service identity or a user, valid until ``expires_at``."""

    kind: SubjectKind
    identity: str
    expires_at: datetime

    def __post_init__(self) -> None:
        own_principal(self.kind, self.identity)  # raises InvalidPrincipal, fixed text
        # A new stdlib UTC datetime: an adapter's tzinfo could raise or shift the time later.
        expires_at = to_utc(self.expires_at)
        if expires_at is None:
            raise InvalidPrincipal("a caller's expires_at must be a timezone-aware datetime")
        object.__setattr__(self, "expires_at", expires_at)

    def __repr__(self) -> str:
        return f"<Caller {self.kind}>"


class MappingProvider(Protocol):
    """Maps a directory identity to principals. Deployment supplies the real provider.

    Raises :class:`MappingUnavailable` on any failure (unreachable, time-out, malformed answer);
    never returns a partial or default set and never normalises an id to make it match.
    """

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]: ...


class CallerAuthenticator(Protocol):
    """Authenticates presented credentials (a token, for example). Deployment supplies it."""

    async def authenticate(self, credentials: str) -> Caller: ...


def _mapped(value: object) -> Principal:
    if type(value) is not Principal:
        raise MappingUnavailable("the mapping provider returned a malformed answer")
    try:
        principal = Principal(value.value)
    except InvalidPrincipal:
        raise MappingUnavailable("the mapping provider returned a malformed answer") from None
    if principal.namespace in RESERVED_NAMESPACES:
        # `public` is never a grant from a directory, and platform principals are never mapped.
        raise MappingUnavailable("the mapping provider returned a reserved principal")
    return principal


async def map_principals(
    provider: MappingProvider,
    identity: DirectoryIdentity,
    timeout_seconds: float = MAPPING_TIMEOUT_SECONDS,
) -> frozenset[Principal]:
    """The principals ``provider`` maps ``identity`` to, checked; :class:`MappingUnavailable` else.

    Any exception, a time-out, a result that is not a ``frozenset`` of :class:`Principal`, or one
    holding ``public`` or a ``service:``/``user:`` principal discards the whole answer. A late
    answer is refused even when the provider swallows the cancellation and returns it; a provider
    that swallows it and never returns is not bounded here, and no answer is used.
    """
    answered = False
    answer: object = None
    try:
        async with asyncio.timeout(timeout_seconds) as cm:
            answer = await provider.principals_for(identity)
        # False if the provider swallowed the cancellation and answered after the deadline.
        answered = not cm.expired()
    except BaseException as error:  # decided after the time-out context exited
        if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
            raise
        # Otherwise raised below, outside this block: the provider's error is not even the context.
    if not answered:
        raise MappingUnavailable("the mapping provider is unavailable") from None
    if type(answer) is not frozenset:
        raise MappingUnavailable("the mapping provider returned a malformed answer")
    return frozenset(_mapped(value) for value in answer)


async def authenticate(
    authenticator: CallerAuthenticator,
    credentials: str,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    timeout_seconds: float = AUTHENTICATION_TIMEOUT_SECONDS,
) -> Caller:
    """The :class:`Caller` for ``credentials``, checked; :class:`AuthenticationFailed` otherwise.

    Credentials that are not exactly a ``str`` or are longer than ``MAX_CREDENTIAL_LENGTH`` are
    refused before the authenticator is called. Any exception, a time-out, a result that is not
    exactly a :class:`Caller`, or a caller whose ``expires_at`` is not after ``now()`` is a failure,
    with one fixed message. A late answer is refused even when the authenticator swallows the
    cancellation and returns it; one that swallows it and never returns is not bounded here, and
    no answer is used.

    The failure is an :class:`AuthenticationUndecided` in two cases: the authenticator raised
    exactly this class, or the time-out was over, **whatever** came after it. A late caller, a late
    refusal and a late error must not differ: that would tell whether the credentials are right.
    """
    if type(credentials) is not str or len(credentials) > MAX_CREDENTIAL_LENGTH:
        raise AuthenticationFailed("authentication failed")
    undecided = False
    limit = asyncio.timeout(timeout_seconds)
    try:
        async with limit:
            caller: object = await authenticator.authenticate(credentials)
        # Refused if the authenticator swallowed the cancellation and answered after the deadline.
        if not limit.expired() and type(caller) is Caller:
            # Validated again before any use: the fields of a given Caller could have been
            # altered, and expires_at is compared only once it is a stdlib UTC datetime.
            checked = Caller(caller.kind, caller.identity, caller.expires_at)
            if now() < checked.expires_at:
                return checked
    except BaseException as error:  # decided after the time-out context exited
        if guard_exceptions.propagates(error, guard_exceptions.cancelling()):
            raise
        # Otherwise raised below, outside this block: the adapter's error is not even the context.
        undecided = type(error) is AuthenticationUndecided
    if undecided or limit.expired():  # asked for every way out of the block above
        raise AuthenticationUndecided("authentication failed") from None
    raise AuthenticationFailed("authentication failed") from None
