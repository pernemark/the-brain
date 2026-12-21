"""Token buckets, pure: no I/O and no clock of their own (M12-10 decision 2, code rule 3).

A bucket holds ``tokens`` as of ``at`` (monotonic seconds). It refills at ``rate`` tokens a second
up to ``burst``. Time that runs backwards adds no tokens, and the bucket keeps the latest ``at`` it
has seen, so the same interval is never counted twice. A cost above the burst is never allowed.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Bucket:
    """The tokens a bucket held at monotonic time ``at``."""

    tokens: float
    at: float


def full(now: float, burst: float) -> Bucket:
    """A bucket holding its whole burst at ``now``."""
    return Bucket(float(burst), now)


def _refilled(bucket: Bucket, now: float, rate: float, burst: float) -> Bucket:
    elapsed = now - bucket.at
    if elapsed <= 0:
        # A clock that goes backwards (or stands still) adds nothing.
        return Bucket(min(bucket.tokens, burst), bucket.at)
    return Bucket(min(burst, bucket.tokens + elapsed * rate), now)


def _wait(tokens: float, rate: float, burst: float, cost: float) -> float:
    if cost > burst:
        return float("inf")
    return max(0.0, (cost - tokens) / rate)


def take(
    bucket: Bucket, now: float, rate: float, burst: float, cost: float
) -> tuple[Bucket, bool, float]:
    """Refill, then take ``cost`` if the bucket holds it.

    Returns the new bucket, whether ``cost`` was taken, and the seconds until ``cost`` tokens will
    be there (0 when taken; infinite when ``cost`` is above the burst)."""
    current = _refilled(bucket, now, rate, burst)
    if cost <= burst and current.tokens >= cost:
        return Bucket(current.tokens - cost, current.at), True, 0.0
    return current, False, _wait(current.tokens, rate, burst, cost)


def peek(bucket: Bucket, now: float, rate: float, burst: float, need: float) -> tuple[bool, float]:
    """Whether the bucket would hold ``need`` tokens at ``now``, and the seconds until it will.
    Changes nothing."""
    current = _refilled(bucket, now, rate, burst)
    if need <= burst and current.tokens >= need:
        return True, 0.0
    return False, _wait(current.tokens, rate, burst, need)


def refund(bucket: Bucket, now: float, rate: float, burst: float, amount: float) -> Bucket:
    """Give ``amount`` tokens back, never above the burst."""
    current = _refilled(bucket, now, rate, burst)
    return Bucket(min(burst, current.tokens + amount), current.at)


def is_full(bucket: Bucket, now: float, rate: float, burst: float) -> bool:
    """Whether the bucket would hold its whole burst at ``now``."""
    return _refilled(bucket, now, rate, burst).tokens >= burst
