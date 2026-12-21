"""In-memory fakes of the identity adapters (spec D7, ADR 0003 rule 5). Synthetic data only.

:class:`FakeMappingProvider` maps a directory identity to principals from an in-memory table:
identity to groups, group to principals (one group may map to principals in several namespaces,
one per connector type), plus principals held directly. Lookups are by exact string; nothing is
normalised. It can be told to fail, to time out (it raises :class:`MappingUnavailable` after its
own short time-out) or to stall (it never answers, for testing the caller's time-out).

:class:`FakeAuthenticator` issues opaque random tokens with an expiry and stores only their
SHA-256 digests. ``authenticate`` compares the presented token's digest with every stored digest
using ``hmac.compare_digest``, without stopping at a match: the pattern for real adapters. Every
refusal raises :class:`AuthenticationFailed` with one fixed message.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta

from brain.core.identity import (
    MAX_CREDENTIAL_LENGTH,
    AuthenticationFailed,
    Caller,
    DirectoryIdentity,
    MappingUnavailable,
)
from brain.core.principals import Principal, SubjectKind, parse_principal

FAKE_TIMEOUT_SECONDS = 0.05


def _principals(values: Iterable[str]) -> frozenset[Principal]:
    return frozenset(parse_principal(value) for value in values)


class FakeMappingProvider:
    """A :class:`brain.core.identity.MappingProvider` over an in-memory table."""

    def __init__(
        self,
        members: Mapping[str, Iterable[str]] | None = None,
        groups: Mapping[str, Iterable[str]] | None = None,
        direct: Mapping[str, Iterable[str]] | None = None,
    ) -> None:
        self._members = {key: tuple(value) for key, value in (members or {}).items()}
        self._groups = {key: _principals(value) for key, value in (groups or {}).items()}
        self._direct = {key: _principals(value) for key, value in (direct or {}).items()}
        self._mode = "ok"
        self.calls = 0

    def fail(self) -> None:
        """Every later call raises :class:`MappingUnavailable`."""
        self._mode = "fail"

    def time_out(self) -> None:
        """Every later call waits, then raises :class:`MappingUnavailable` on its own time-out."""
        self._mode = "time_out"

    def stall(self) -> None:
        """Every later call waits forever (the caller's time-out must end it)."""
        self._mode = "stall"

    def recover(self) -> None:
        self._mode = "ok"

    async def principals_for(self, identity: DirectoryIdentity) -> frozenset[Principal]:
        self.calls += 1
        if self._mode == "fail":
            raise MappingUnavailable("the directory is unavailable")
        if self._mode == "time_out":
            try:
                async with asyncio.timeout(FAKE_TIMEOUT_SECONDS):
                    await asyncio.Event().wait()
            except TimeoutError:
                raise MappingUnavailable("the directory timed out") from None
        if self._mode == "stall":
            await asyncio.Event().wait()
        key = identity.identity
        mapped = set(self._direct.get(key, frozenset()))
        for group in self._members.get(key, ()):
            mapped |= self._groups.get(group, frozenset())
        return frozenset(mapped)


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


class FakeAuthenticator:
    """A :class:`brain.core.identity.CallerAuthenticator` issuing opaque tokens with expiry."""

    def __init__(self, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now
        self._tokens: dict[bytes, Caller] = {}

    def issue(self, kind: SubjectKind, identity: str, ttl: timedelta) -> str:
        """A new token for the caller, valid for ``ttl`` from now. Only its digest is kept."""
        if ttl <= timedelta(0):
            raise ValueError("ttl must be positive")
        caller = Caller(kind, identity, self._now() + ttl)
        token = secrets.token_urlsafe(32)
        self._tokens[_digest(token)] = caller
        return token

    async def authenticate(self, credentials: str) -> Caller:
        if (
            type(credentials) is not str
            or not 0 < len(credentials) <= MAX_CREDENTIAL_LENGTH
            or not credentials.isascii()
        ):
            raise AuthenticationFailed("authentication failed")
        presented = _digest(credentials)
        found: Caller | None = None
        for stored, caller in list(self._tokens.items()):
            # Every digest is compared, in constant time, and the loop never stops early.
            if hmac.compare_digest(stored, presented):
                found = caller
        if found is None or not self._now() < found.expires_at:
            raise AuthenticationFailed("authentication failed")
        return found
