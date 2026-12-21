"""Token buckets, pure (M12-10 criterion 3). No clock: every time is given."""

from __future__ import annotations

import dataclasses
import math

import pytest

from brain.api.rate_limit_calc import Bucket, full, is_full, peek, refund, take

RATE = 2.0  # tokens a second: one token every 0.5 s, exact in binary floating point
BURST = 4


def test_a_bucket_is_an_exact_frozen_pair() -> None:
    bucket = Bucket(1.0, 2.0)
    assert [f.name for f in dataclasses.fields(Bucket)] == ["tokens", "at"]
    with pytest.raises(dataclasses.FrozenInstanceError):
        bucket.tokens = 3.0  # type: ignore[misc]


def test_the_burst_is_allowed_and_one_more_is_refused() -> None:
    bucket = full(0.0, BURST)
    for _ in range(BURST):
        bucket, allowed, wait = take(bucket, 0.0, RATE, BURST, 1)
        assert allowed
        assert wait == 0.0
    bucket, allowed, wait = take(bucket, 0.0, RATE, BURST, 1)
    assert not allowed
    assert wait == 0.5


def test_refill_at_the_exact_boundary_and_one_millisecond_before() -> None:
    empty = Bucket(0.0, 10.0)
    _, allowed, wait = take(empty, 10.499, RATE, BURST, 1)
    assert not allowed
    assert wait == pytest.approx(0.001)
    after, allowed, wait = take(empty, 10.5, RATE, BURST, 1)
    assert allowed
    assert wait == 0.0
    assert after == Bucket(0.0, 10.5)


def test_the_boundary_at_a_fast_rate() -> None:
    # 128 tokens a second: 1 ms before the boundary is 0.128 tokens short, so any tolerance in the
    # comparison up to that size shows.
    empty = Bucket(0.0, 0.0)
    _, allowed, _ = take(empty, 1 / 128 - 0.001, 128.0, BURST, 1)
    assert not allowed
    _, allowed, _ = take(empty, 1 / 128, 128.0, BURST, 1)
    assert allowed


def test_the_burst_caps_the_refill_after_a_long_idle() -> None:
    bucket = Bucket(0.0, 0.0)
    for _ in range(BURST):
        bucket, allowed, _ = take(bucket, 3600.0, RATE, BURST, 1)
        assert allowed
    _, allowed, _ = take(bucket, 3600.0, RATE, BURST, 1)
    assert not allowed
    assert is_full(Bucket(0.0, 0.0), 3600.0, RATE, BURST)
    assert refund(Bucket(BURST, 0.0), 3600.0, RATE, BURST, 1).tokens == BURST


def test_a_clock_that_goes_backwards_adds_no_tokens() -> None:
    bucket = Bucket(0.0, 100.0)
    back, allowed, wait = take(bucket, 50.0, RATE, BURST, 1)
    assert not allowed
    assert back.tokens == 0.0
    assert back.at == 100.0  # the latest time seen is kept, so no interval counts twice
    assert wait == 0.5
    assert peek(bucket, 50.0, RATE, BURST, 1) == (False, 0.5)
    # Forward again: only the time after 100.0 counts.
    _, allowed, _ = take(back, 100.25, RATE, BURST, 1)
    assert not allowed
    _, allowed, _ = take(back, 100.5, RATE, BURST, 1)
    assert allowed


def test_a_cost_above_the_burst_is_never_allowed() -> None:
    bucket = Bucket(BURST, 0.0)
    for now in (0.0, 1.0, 1e9):
        _, allowed, wait = take(bucket, now, RATE, BURST, BURST + 1)
        assert not allowed
        assert math.isinf(wait)
        assert peek(bucket, now, RATE, BURST, BURST + 1)[0] is False


@pytest.mark.parametrize(("tokens", "elapsed"), [(0.0, 0.0), (0.25, 0.0), (0.5, 0.1), (0.9, 0.0)])
def test_retry_after_matches_the_refill_arithmetic(tokens: float, elapsed: float) -> None:
    bucket = Bucket(tokens, 0.0)
    _, allowed, wait = take(bucket, elapsed, RATE, BURST, 1)
    assert not allowed
    assert wait == pytest.approx((1 - (tokens + elapsed * RATE)) / RATE)
    # After exactly that wait the token is there.
    _, allowed, _ = take(bucket, elapsed + wait, RATE, BURST, 1)
    assert allowed


def test_peek_changes_nothing_and_refund_is_capped() -> None:
    bucket = Bucket(1.0, 0.0)
    assert peek(bucket, 0.0, RATE, BURST, 1) == (True, 0.0)
    assert bucket == Bucket(1.0, 0.0)
    assert refund(Bucket(3.5, 0.0), 0.0, RATE, BURST, 1).tokens == BURST
    assert refund(Bucket(1.0, 0.0), 0.0, RATE, BURST, 1).tokens == 2.0


@pytest.mark.parametrize("cost", [1, 2, BURST])
def test_a_bucket_a_hair_short_is_refused(cost: int) -> None:
    # No tolerance: the largest float below ``cost`` is not enough.
    short = Bucket(math.nextafter(float(cost), 0.0), 5.0)
    assert peek(short, 5.0, RATE, BURST, cost)[0] is False
    assert take(short, 5.0, RATE, BURST, cost)[1] is False
    assert peek(Bucket(float(cost), 5.0), 5.0, RATE, BURST, cost) == (True, 0.0)
