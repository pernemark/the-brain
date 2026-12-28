"""The limiter (M12-10 criterion 5): admit and settle, the bounded table and the overflow pair.

Unit cases drive ``RateLimiter`` directly with an injected clock; the cases through the app use
``tests.api.limit_support`` on real PostgreSQL. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from brain.api import rate_limiter
from brain.api.rate_limiter import Admission, Limits, RateLimiter, Throttled
from brain.config import Settings
from brain.core.identity import AuthenticationFailed, Caller
from tests.api.limit_support import TOO_MANY_BODY, Monotonic, limited

pytestmark = pytest.mark.anyio

LIMITS = Limits(rate=2.0, burst=4, failure_rate=0.5, failure_burst=3, clients=100)
KEY = "198.51.100.7"


def make(limits: Limits = LIMITS) -> tuple[RateLimiter, Monotonic]:
    clock = Monotonic()
    return RateLimiter(limits, clock), clock


def admitted(result: Admission | Throttled) -> Admission:
    assert isinstance(result, Admission), result
    return result


def test_the_request_burst_then_429_then_refill() -> None:
    limiter, clock = make()
    for _ in range(LIMITS.burst):
        limiter.settle(admitted(limiter.admit(KEY, clock())), "ok", clock())
    refused = limiter.admit(KEY, clock())
    assert refused == Throttled("requests", 0.5)
    clock.advance(0.5)
    admitted(limiter.admit(KEY, clock()))


def test_the_failure_burst_then_429_then_refill() -> None:
    limiter, clock = make()
    for _ in range(LIMITS.failure_burst):
        limiter.settle(admitted(limiter.admit(KEY, clock())), "rejected", clock())
    assert limiter.admit(KEY, clock()) == Throttled("failures", 2.0)
    clock.advance(2.0)
    admitted(limiter.admit(KEY, clock()))


@pytest.mark.parametrize("outcome", ["ok", "error", "timeout", "unconfigured"])
def test_an_outcome_the_client_did_not_cause_gives_its_token_back(outcome: str) -> None:
    limits = Limits(rate=1000.0, burst=1000, failure_rate=0.5, failure_burst=3, clients=100)
    limiter, clock = make(limits)
    for _ in range(100):
        result = limiter.admit(KEY, clock())
        limiter.settle(admitted(result), outcome, clock())
        clock.advance(0.01)


@pytest.mark.parametrize("outcome", ["rejected", "no_credentials", None, "anything else"])
def test_the_token_is_kept_for_the_clients_own_failures_and_unknown_outcomes(
    outcome: str | None,
) -> None:
    limiter, clock = make()
    for _ in range(LIMITS.failure_burst):
        limiter.settle(admitted(limiter.admit(KEY, clock())), outcome, clock())
    assert isinstance(limiter.admit(KEY, clock()), Throttled)


def test_a_second_settle_does_nothing() -> None:
    limiter, clock = make(dataclasses.replace(LIMITS, burst=100))
    first = admitted(limiter.admit(KEY, clock()))
    for _ in range(LIMITS.failure_burst - 1):
        limiter.settle(admitted(limiter.admit(KEY, clock())), "rejected", clock())
    limiter.settle(first, "ok", clock())
    limiter.settle(first, "ok", clock())  # would give a second token back
    last = admitted(limiter.admit(KEY, clock()))
    refused = limiter.admit(KEY, clock())
    assert isinstance(refused, Throttled)
    assert refused.bucket == "failures"
    limiter.settle(last, "rejected", clock())
    limiter.settle(last, "rejected", clock())
    # Nothing is in flight: the entry is idle again once its buckets refill.
    clock.advance(60)
    assert limiter._idle(limiter._entry(KEY, clock()), clock())
    assert limiter._entry(KEY, clock()).pending == 0


def test_admissions_in_flight_hold_their_tokens() -> None:
    limiter, clock = make()
    held = [admitted(limiter.admit(KEY, clock())) for _ in range(LIMITS.failure_burst)]
    assert limiter.admit(KEY, clock()) == Throttled("failures", 2.0)
    limiter.settle(held[0], "ok", clock())
    admitted(limiter.admit(KEY, clock()))


def test_two_keys_are_independent() -> None:
    limiter, clock = make()
    for _ in range(LIMITS.failure_burst):
        limiter.settle(admitted(limiter.admit(KEY, clock())), "rejected", clock())
    assert isinstance(limiter.admit(KEY, clock()), Throttled)
    admitted(limiter.admit("198.51.100.8", clock()))


def test_a_full_table_of_busy_keys_sends_new_keys_to_the_overflow_pair() -> None:
    limits = Limits(rate=2.0, burst=4, failure_rate=0.5, failure_burst=3, clients=100)
    limiter, clock = make(limits)
    busy = [f"10.0.0.{i}" for i in range(100)]
    for key in busy:
        limiter.settle(admitted(limiter.admit(key, clock())), "rejected", clock())
    assert len(limiter) == 100
    # Two new keys share the overflow pair: a burst on one throttles the other.
    for _ in range(limits.failure_burst):
        limiter.settle(admitted(limiter.admit("203.0.113.1", clock())), "rejected", clock())
    assert isinstance(limiter.admit("203.0.113.2", clock()), Throttled)
    assert len(limiter) == 100
    assert set(limiter._table) == set(busy)  # no busy entry was evicted


def test_an_idle_entry_is_evicted_when_a_new_key_arrives() -> None:
    limits = Limits(rate=2.0, burst=4, failure_rate=0.5, failure_burst=3, clients=100)
    limiter, clock = make(limits)
    for i in range(100):
        limiter.settle(admitted(limiter.admit(f"10.0.0.{i}", clock())), "rejected", clock())
    clock.advance(60.0)  # every bucket is full again: every entry is idle
    admitted(limiter.admit("203.0.113.1", clock()))
    assert "10.0.0.0" not in limiter._table
    assert "203.0.113.1" in limiter._table
    assert len(limiter) == 100


def test_an_entry_with_a_request_in_flight_is_not_idle() -> None:
    limits = Limits(rate=2.0, burst=4, failure_rate=0.5, failure_burst=3, clients=100)
    limiter, clock = make(limits)
    held = admitted(limiter.admit("10.0.0.0", clock()))
    for i in range(1, 100):
        limiter.settle(admitted(limiter.admit(f"10.0.0.{i}", clock())), "ok", clock())
    clock.advance(60.0)  # buckets full, but the first key's request is still in flight
    admitted(limiter.admit("203.0.113.1", clock()))
    assert "10.0.0.0" in limiter._table
    assert "203.0.113.1" not in limiter._table
    limiter.settle(held, "ok", clock())


def test_the_table_stays_bounded() -> None:
    limits = Limits(rate=2.0, burst=4, failure_rate=0.5, failure_burst=3, clients=100)
    limiter, clock = make(limits)
    for i in range(10_000):
        result = limiter.admit(f"key-{i}", clock())
        if isinstance(result, Admission):
            limiter.settle(result, "ok" if i % 2 else "rejected", clock())
        assert len(limiter) <= limits.clients
        clock.advance(0.001)


def test_built_from_settings() -> None:
    settings = Settings.model_validate(
        {"api_rate_limit_burst": 7, "api_trusted_proxies": ["192.0.2.0/24"]}
    )
    limiter = RateLimiter.from_settings(settings, Monotonic())
    assert limiter.limits.burst == 7
    assert limiter.limits.failure_burst == 10
    assert limiter.limits.clients == 10_000
    assert [str(n) for n in limiter.trusted] == ["192.0.2.0/24"]
    assert {"ok", "error", "timeout", "undecided", "unconfigured"} == rate_limiter.REFUNDED


# --- through the app ----------------------------------------------------------------------------


async def test_after_the_failure_burst_valid_credentials_are_refused_unseen(db_url: str) -> None:
    harness = limited(db_url)
    for _ in range(10):  # the default failure burst
        response = await harness.get(token="wrong-token")
        assert response.status_code == 401
    calls = harness.authenticator.calls
    response = await harness.get(token=harness.user_token())
    assert response.status_code == 429
    assert response.content == TOO_MANY_BODY
    assert harness.authenticator.calls == calls  # the adapter never saw the valid token
    harness.clock.advance(5.0)  # one failure token at 0.2 a second
    assert (await harness.get(token=harness.user_token())).status_code == 200


async def test_sequential_ok_requests_never_meet_the_failure_bucket(db_url: str) -> None:
    harness = limited(db_url)
    token = harness.user_token()
    for _ in range(100):
        response = await harness.get(token=token)
        assert response.status_code == 200
        harness.clock.advance(0.05)  # 20 a second: within the request limit


class Blocking:
    """An adapter that blocks until released, then refuses or accepts."""

    def __init__(self) -> None:
        self.entered = 0
        self.release = asyncio.Event()

    async def authenticate(self, credentials: str) -> Caller:
        self.entered += 1
        await self.release.wait()
        raise AuthenticationFailed("authentication failed")


async def test_a_request_cancelled_in_the_adapter_keeps_its_token(db_url: str) -> None:
    blocking = Blocking()
    harness = limited(db_url, authenticator=blocking)
    tasks = [asyncio.create_task(harness.get(token="wrong")) for _ in range(10)]
    while blocking.entered < 10:
        await asyncio.sleep(0)
    for task in tasks:
        task.cancel()
    results: list[Any] = await asyncio.gather(*tasks, return_exceptions=True)
    assert all(isinstance(r, asyncio.CancelledError) for r in results)
    response = await harness.get(token=harness.user_token())
    assert response.status_code == 429
    assert blocking.entered == 10
