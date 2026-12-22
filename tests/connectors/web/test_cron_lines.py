"""M04-18: the cron lines of the scheduled sync tests never share a due time. Pure, no services."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from brain.core.cron_calc import previous_at_or_before

from .sync_support import CronLines


@dataclass
class Clock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now


@pytest.mark.parametrize("minute", [45, 15])
def test_lines_across_a_minute_boundary_have_their_own_due_times(minute: int) -> None:
    start = datetime(2026, 1, 15, 10, minute, 59, 900_000, tzinfo=UTC)
    clock = Clock(start)
    lines = CronLines(clock)
    first = lines.next_cron()
    first_due = previous_at_or_before(first, clock())
    assert first_due <= clock()
    clock.now = start + timedelta(milliseconds=200)  # hh:(mm+1):00.1
    second = lines.next_cron()
    second_due = previous_at_or_before(second, clock())
    assert second_due <= clock()
    assert first_due != second_due
    anchor = start.replace(second=0, microsecond=0)
    assert [first_due, second_due] == [anchor - timedelta(minutes=n) for n in (1, 2)]


def test_thirty_lines_with_an_advancing_clock_are_distinct() -> None:
    seeded = random.Random(418)
    clock = Clock(datetime(2026, 1, 15, 10, 45, 59, 900_000, tzinfo=UTC))
    started = clock.now
    lines = CronLines(clock)
    due: list[datetime] = []
    for _ in range(30):
        found = previous_at_or_before(lines.next_cron(), clock())
        assert started - timedelta(hours=1) < found <= clock()
        due.append(found)
        clock.now += timedelta(seconds=seeded.uniform(0, 70))
    assert len(set(due)) == 30


def test_a_repeated_due_time_fails_at_once() -> None:
    lines = CronLines(Clock(datetime(2026, 1, 15, 10, 45, 30, tzinfo=UTC)))
    lines.next_cron()
    lines.back = 0  # the next line is the first one again
    with pytest.raises(AssertionError, match="repeats the due time 2026-01-15T10:44:00"):
        lines.next_cron()
