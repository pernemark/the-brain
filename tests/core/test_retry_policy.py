"""``retry_policy`` (M02-4 criterion 7): pure backoff and deterministic jitter, no database."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import pytest

from brain.core import retry_policy as rp

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
FIXED_ID = UUID("12345678-1234-5678-1234-567812345678")


@pytest.mark.parametrize(
    ("attempts", "seconds"),
    [(1, 30), (2, 60), (3, 120), (4, 240), (5, 480), (6, 960), (7, 1920), (8, 3600), (9, 3600)],
)
def test_backoff_doubles_then_stops_at_the_cap(attempts: int, seconds: int) -> None:
    assert rp.backoff_seconds(attempts) == seconds


def test_backoff_never_decreases_and_never_exceeds_the_cap() -> None:
    values = [rp.backoff_seconds(n) for n in range(1, 200)]
    assert values == sorted(values)
    assert max(values) == rp.CAP_SECONDS


@pytest.mark.parametrize("attempts", [10**6, 2**63, 2**200])
def test_huge_attempt_counts_do_not_overflow(attempts: int) -> None:
    assert rp.backoff_seconds(attempts) == rp.CAP_SECONDS
    assert rp.delay_seconds(attempts, FIXED_ID) <= rp.CAP_SECONDS


@pytest.mark.parametrize("attempts", [0, -1, True, 1.5, "1", None])
def test_attempts_must_be_an_integer_of_at_least_one(attempts: Any) -> None:
    with pytest.raises(ValueError, match="attempts"):
        rp.backoff_seconds(attempts)
    with pytest.raises(ValueError, match="attempts"):
        rp.next_run_after(attempts, NOW, FIXED_ID)


def test_jitter_is_deterministic_and_fixed_across_processes() -> None:
    # Golden values: they break if the jitter ever depends on the process (hash(), random, time).
    assert rp.jitter_fraction(FIXED_ID, 1) == pytest.approx(0.013773213581773885, abs=1e-15)
    assert rp.jitter_fraction(FIXED_ID, 2) == pytest.approx(0.0743631331431705, abs=1e-15)
    assert rp.delay_seconds(3, FIXED_ID) == pytest.approx(90.18253273578216, abs=1e-12)
    assert rp.next_run_after(3, NOW, FIXED_ID) == rp.next_run_after(3, NOW, FIXED_ID)


def test_jitter_comes_from_the_job_id_and_the_attempt() -> None:
    fractions = {rp.jitter_fraction(uuid4(), 1) for _ in range(200)}
    assert len(fractions) > 190
    assert len({rp.jitter_fraction(FIXED_ID, n) for n in range(1, 30)}) > 25


def test_jitter_only_shortens_the_delay_by_up_to_the_fraction() -> None:
    for attempts in (1, 2, 5, 8, 50):
        base = rp.backoff_seconds(attempts)
        for _ in range(100):
            fraction = rp.jitter_fraction(uuid4(), attempts)
            assert 0 <= fraction < rp.JITTER_FRACTION
        for _ in range(100):
            delay = rp.delay_seconds(attempts, uuid4())
            assert base * (1 - rp.JITTER_FRACTION) < delay <= base


def test_jobs_that_fail_together_do_not_all_retry_together_even_at_the_cap() -> None:
    at_cap = {rp.delay_seconds(50, uuid4()) for _ in range(100)}
    assert len(at_cap) > 90
    assert max(at_cap) <= rp.CAP_SECONDS


def test_next_run_after_adds_the_delay_to_now_in_utc() -> None:
    due = rp.next_run_after(2, NOW, FIXED_ID)
    assert due == NOW + timedelta(seconds=rp.delay_seconds(2, FIXED_ID))
    assert type(due) is datetime
    assert due.tzinfo is UTC
    assert due > NOW


@pytest.mark.parametrize(
    "now",
    [
        datetime(2030, 1, 1, 12, 0),
        datetime(2030, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=2))),
        "2030-01-01T12:00:00+00:00",
        None,
    ],
)
def test_now_must_be_exactly_a_utc_datetime(now: Any) -> None:
    with pytest.raises(ValueError, match="now"):
        rp.next_run_after(1, now, FIXED_ID)


def test_a_datetime_subclass_is_refused() -> None:
    class Stamp(datetime):
        pass

    with pytest.raises(ValueError, match="now"):
        rp.next_run_after(1, Stamp(2030, 1, 1, tzinfo=UTC), FIXED_ID)
