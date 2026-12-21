"""The constants and cutoff times of the queue maintenance (M12-9). Pure: no I/O, no clock read.

Every cutoff is a function of ``now`` and the settings, so the sweep and the purge can be tested
with an injected clock. ``now`` must be exactly a ``datetime`` with ``tzinfo`` ``timezone.utc``
(the rule of ``job_types.read_clock``).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from brain.config import Settings
from brain.core.job_types import InvalidJob

PURGE_BATCH = 1000
# A run with no recorded owner (from before migration 0010, or from a worker not yet upgraded) is
# stale once it has run for this long: the longest lease a job may hold.
UNOWNED_RUN_STALE_AFTER = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Cutoffs:
    """A run with no owner that started at or before ``unowned_started_before`` is stale; a
    ``succeeded`` job whose ``updated_at`` is at or before ``succeeded_before``, and a ``dead`` one
    at or before ``dead_before``, is past its retention window."""

    unowned_started_before: datetime
    succeeded_before: datetime
    dead_before: datetime


def check_now(now: object) -> datetime:
    if type(now) is not datetime or now.tzinfo is not UTC:
        raise InvalidJob("the clock must return a datetime with tzinfo timezone.utc")
    return now


def cutoffs(now: datetime, settings: Settings) -> Cutoffs:
    moment = check_now(now)
    return Cutoffs(
        unowned_started_before(moment),
        moment - timedelta(seconds=settings.job_retention_succeeded_seconds),
        moment - timedelta(seconds=settings.job_retention_dead_seconds),
    )


def unowned_started_before(now: datetime) -> datetime:
    """A run with no owner that started at or before this time is stale."""
    return check_now(now) - UNOWNED_RUN_STALE_AFTER
