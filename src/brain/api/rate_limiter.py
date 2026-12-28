"""The per-client rate limit applied before authentication (M12-10 decisions 2, 4 and 11).

Every client key (``brain.api.client_key_calc``) has two token buckets (``rate_limit_calc``):

- **Requests.** Every run request takes one token (``BRAIN_API_RATE_LIMIT_PER_SECOND`` and
  ``BRAIN_API_RATE_LIMIT_BURST``).
- **Authentication failures.** Before the authenticator is called, the request reserves one token
  (``BRAIN_API_AUTH_FAILURE_PER_SECOND`` and ``BRAIN_API_AUTH_FAILURE_BURST``). :meth:`admit`
  checks and takes both in one synchronous call, with no ``await`` between the checks and the
  takes. :meth:`settle` keeps the reserved token for ``rejected`` and ``no_credentials`` and gives
  it back (never above the burst) for ``ok``, ``error``, ``timeout``, ``undecided`` and
  ``unconfigured``: the
  client did not cause those. Anything else, a request cancelled before its outcome is known
  included, keeps the token (fail closed). So concurrent requests on one key never have more
  authenticator calls in flight than failure tokens available, and at most ``burst + rate * t``
  guesses reach the adapter in any period ``t``. A client with more concurrent authenticated
  requests in flight than the failure burst waits for its own earlier requests.

Memory is bounded (decision 4): at most ``BRAIN_API_RATE_LIMIT_CLIENTS`` keys in least recently
used order. When the table is full, the least recently used entry is evicted only if it is idle
(both buckets full and no request of its own in flight); otherwise the new key shares the one
overflow bucket pair, which is never evicted. No key ever gets an unlimited bucket. The cost of
failing closed: an attacker holding many /64 prefixes can keep the table full of busy keys, so
every new client shares the overflow pair, and a few failed authentications there give a 429 to
valid credentials too.

Not covered: limits are per process, so N processes allow N times the rate (a shared limiter
would need a new service); an attack spread over many /64 prefixes is the ingress's job. The
limiter holds only client keys and numbers, never a credential, a header or a caller.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, NamedTuple

from brain.api import rate_limit_calc as calc
from brain.config import Settings
from brain.core.trusted_proxy_policy import Network

# The outcomes whose reserved failure token is given back: the client did not cause them.
REFUNDED: Final = frozenset({"ok", "error", "timeout", "undecided", "unconfigured"})
REQUESTS: Final = "requests"
FAILURES: Final = "failures"


@dataclass(frozen=True)
class Limits:
    """The rates (tokens a second), bursts and table size of a limiter."""

    rate: float
    burst: int
    failure_rate: float
    failure_burst: int
    clients: int
    trusted: tuple[Network, ...] = ()


class Throttled(NamedTuple):
    """A refused admission: which bucket was empty and the seconds until it holds a token."""

    bucket: str
    retry_after: float


class _Entry:
    """One key's two buckets and the number of its admissions not yet settled."""

    def __init__(self, now: float, limits: Limits) -> None:
        self.requests = calc.full(now, limits.burst)
        self.failures = calc.full(now, limits.failure_burst)
        self.pending = 0

    def __repr__(self) -> str:
        return "<Entry>"


class Admission:
    """One admitted request and its reserved failure token, settled exactly once."""

    def __init__(self, entry: _Entry) -> None:
        self._entry: _Entry | None = entry

    def __repr__(self) -> str:
        return "<Admission>"


class RateLimiter:
    """Two token buckets per client key, a bounded table and one shared overflow pair."""

    def __init__(self, limits: Limits, clock: Callable[[], float] = time.monotonic) -> None:
        self.limits = limits
        self.now = clock
        self._table: OrderedDict[str, _Entry] = OrderedDict()
        self._overflow = _Entry(clock(), limits)

    @classmethod
    def from_settings(
        cls, settings: Settings, clock: Callable[[], float] = time.monotonic
    ) -> RateLimiter:
        limits = Limits(
            settings.api_rate_limit_per_second,
            settings.api_rate_limit_burst,
            settings.api_auth_failure_per_second,
            settings.api_auth_failure_burst,
            settings.api_rate_limit_clients,
            tuple(settings.api_trusted_proxies),
        )
        return cls(limits, clock)

    def __repr__(self) -> str:
        return f"<RateLimiter keys={len(self._table)}>"

    @property
    def trusted(self) -> tuple[Network, ...]:
        return self.limits.trusted

    def __len__(self) -> int:
        return len(self._table)

    def _idle(self, entry: _Entry, now: float) -> bool:
        limits = self.limits
        return (
            entry.pending == 0
            and calc.is_full(entry.requests, now, limits.rate, limits.burst)
            and calc.is_full(entry.failures, now, limits.failure_rate, limits.failure_burst)
        )

    def _entry(self, key: str, now: float) -> _Entry:
        entry = self._table.get(key)
        if entry is not None:
            self._table.move_to_end(key)
            return entry
        if len(self._table) >= self.limits.clients:
            oldest_key, oldest = next(iter(self._table.items()))
            if not self._idle(oldest, now):
                return self._overflow
            del self._table[oldest_key]
        entry = _Entry(now, self.limits)
        self._table[key] = entry
        return entry

    def admit(self, key: str, now: float) -> Admission | Throttled:
        """Take one request token and reserve one failure token for ``key``, or refuse.

        One synchronous step: nothing can run between the checks and the takes."""
        limits = self.limits
        entry = self._entry(key, now)
        ok, wait = calc.peek(entry.requests, now, limits.rate, limits.burst, 1)
        if not ok:
            return Throttled(REQUESTS, wait)
        ok, wait = calc.peek(entry.failures, now, limits.failure_rate, limits.failure_burst, 1)
        if not ok:
            return Throttled(FAILURES, wait)
        entry.requests, _, _ = calc.take(entry.requests, now, limits.rate, limits.burst, 1)
        entry.failures, _, _ = calc.take(
            entry.failures, now, limits.failure_rate, limits.failure_burst, 1
        )
        entry.pending += 1
        return Admission(entry)

    def settle(self, admission: Admission, outcome: str | None, now: float) -> None:
        """Keep the reserved failure token, or give it back for an outcome in :data:`REFUNDED`.

        ``outcome`` is ``None`` when it is not known (a cancelled request): the token is kept. A
        second call for the same admission does nothing."""
        entry = admission._entry
        if entry is None:
            return
        admission._entry = None
        entry.pending -= 1
        if outcome in REFUNDED:
            limits = self.limits
            entry.failures = calc.refund(
                entry.failures, now, limits.failure_rate, limits.failure_burst, 1
            )
