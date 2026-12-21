"""Retry timing for failed jobs (pure: no I/O, no clock, no randomness).

The delay before attempt ``n + 1`` is exponential: ``BASE_SECONDS * 2 ** (n - 1)``, capped at
``CAP_SECONDS``. Jitter spreads retries of many jobs that failed together (a source that was down)
so they do not return in one burst. It is deterministic: a fraction of the delay, up to
``JITTER_FRACTION``, is taken off, chosen from a hash of the job id and the attempt number, so the
same job and attempt always get the same delay and the delay never exceeds the cap.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID

BASE_SECONDS = 30.0
CAP_SECONDS = 3600.0
JITTER_FRACTION = 0.25
# 2 ** 63 seconds is far beyond the cap; limiting the exponent keeps the arithmetic small and exact.
_MAX_EXPONENT = 62
_MAX_ATTEMPTS = 2**63 - 1  # what the jitter hash takes; larger counts all hash alike


def _check_attempts(attempts: int) -> None:
    if type(attempts) is not int or attempts < 1:
        raise ValueError("attempts must be an integer of at least 1")


def backoff_seconds(attempts: int) -> float:
    """The delay after ``attempts`` failed attempts, before jitter: 30, 60, 120, ..."""
    _check_attempts(attempts)
    return min(CAP_SECONDS, BASE_SECONDS * 2 ** min(attempts - 1, _MAX_EXPONENT))


def jitter_fraction(job_id: UUID, attempts: int) -> float:
    """A fixed number in ``[0, JITTER_FRACTION)`` for this job and attempt."""
    _check_attempts(attempts)
    digest = hashlib.sha256(job_id.bytes + min(attempts, _MAX_ATTEMPTS).to_bytes(8, "big")).digest()
    unit = int.from_bytes(digest[:8], "big") / 2**64  # [0, 1)
    return unit * JITTER_FRACTION


def delay_seconds(attempts: int, job_id: UUID) -> float:
    """The delay after ``attempts`` failed attempts, with jitter: in ``(base * 0.75, base]``."""
    return backoff_seconds(attempts) * (1.0 - jitter_fraction(job_id, attempts))


def next_run_after(attempts: int, now: datetime, job_id: UUID) -> datetime:
    """When a job that has just failed its ``attempts``-th attempt may run again.

    ``now`` must be exactly a ``datetime`` in UTC (``timezone.utc``); the result is in UTC too.
    """
    if type(now) is not datetime or now.tzinfo is not UTC:
        raise ValueError("now must be a datetime with tzinfo timezone.utc")
    return now + timedelta(seconds=delay_seconds(attempts, job_id))
