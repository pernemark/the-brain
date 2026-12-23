"""``brain.core.cron_calc`` (M02-5 criterion 1): five-field cron in UTC, pure, table-driven."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from typing import Any

import pytest

from brain.core import cron_calc
from brain.core.cron_calc import InvalidCron, longest_gap, next_after, previous_at_or_before


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


NEXT = [
    # (expression, after, expected)
    ("* * * * *", "2030-01-01 12:00:00", "2030-01-01 12:01:00"),
    ("* * * * *", "2030-01-01 12:00:59", "2030-01-01 12:01:00"),  # seconds are ignored
    ("*/15 * * * *", "2030-01-01 12:00:00", "2030-01-01 12:15:00"),  # strictly after a due time
    ("*/15 * * * *", "2030-01-01 12:46:00", "2030-01-01 13:00:00"),
    ("0 3 * * *", "2030-01-01 03:00:00", "2030-01-02 03:00:00"),
    ("0 3 * * *", "2030-01-01 02:59:30", "2030-01-01 03:00:00"),
    ("5,35 8-10 * * *", "2030-01-01 10:35:00", "2030-01-02 08:05:00"),
    ("0-30/10 1 * * *", "2030-01-01 01:10:00", "2030-01-01 01:20:00"),
    ("0 0 1 * *", "2030-01-31 23:59:00", "2030-02-01 00:00:00"),
    ("0 0 1 1 *", "2030-01-01 00:00:00", "2031-01-01 00:00:00"),
    ("30 4 1,15 * *", "2030-01-15 04:30:00", "2030-02-01 04:30:00"),
    # month ends: a 31st skips the shorter months
    ("0 0 31 * *", "2030-01-31 00:00:00", "2030-03-31 00:00:00"),
    ("0 0 31 * *", "2030-03-31 00:00:00", "2030-05-31 00:00:00"),
    ("0 0 30 * *", "2030-01-30 00:00:00", "2030-03-30 00:00:00"),
    ("0 0 31 4,6,9,11,12 *", "2030-04-01 00:00:00", "2030-12-31 00:00:00"),
    ("59 23 28-31 * *", "2030-02-28 23:59:00", "2030-03-28 23:59:00"),
    # leap years: February 29 only exists in leap years, and 2100 is not one
    ("0 0 29 2 *", "2024-02-29 00:00:00", "2028-02-29 00:00:00"),
    ("0 0 29 2 *", "2030-01-01 00:00:00", "2032-02-29 00:00:00"),
    ("0 0 29 2 *", "2096-02-29 00:00:00", "2104-02-29 00:00:00"),
    ("0 0 28 2 *", "2100-02-27 00:00:00", "2100-02-28 00:00:00"),
    ("0 0 * 3 *", "2024-02-29 23:59:00", "2024-03-01 00:00:00"),
    # day of week (0 and 7 are Sunday); 2030-01-01 is a Tuesday
    ("0 9 * * 1", "2030-01-01 00:00:00", "2030-01-07 09:00:00"),
    ("0 9 * * 0", "2030-01-01 00:00:00", "2030-01-06 09:00:00"),
    ("0 9 * * 7", "2030-01-01 00:00:00", "2030-01-06 09:00:00"),
    ("0 9 * * 1-5", "2030-01-04 09:00:00", "2030-01-07 09:00:00"),
    ("0 9 * * 6,0", "2030-01-01 00:00:00", "2030-01-05 09:00:00"),
    # both day fields restricted: either matches (the 13th, or any Friday)
    ("0 0 13 * 5", "2030-01-01 00:00:00", "2030-01-04 00:00:00"),
    ("0 0 13 * 5", "2030-01-11 00:00:00", "2030-01-13 00:00:00"),
    # a star field leaves the other restricted field alone
    ("0 0 13 * *", "2030-01-01 00:00:00", "2030-01-13 00:00:00"),
    ("0 0 */10 * *", "2030-01-11 00:00:00", "2030-01-21 00:00:00"),
    # the year rolls over
    ("0 0 * * *", "2030-12-31 23:59:00", "2031-01-01 00:00:00"),
]


@pytest.mark.parametrize(("expression", "after", "expected"), NEXT)
def test_next_after(expression: str, after: str, expected: str) -> None:
    result = next_after(expression, at(after))
    assert result == at(expected)
    assert type(result) is datetime
    assert result.tzinfo is UTC
    assert result.second == 0
    assert result.microsecond == 0


PREVIOUS = [
    ("* * * * *", "2030-01-01 12:00:00", "2030-01-01 12:00:00"),  # at or before
    ("* * * * *", "2030-01-01 12:00:59", "2030-01-01 12:00:00"),
    ("*/15 * * * *", "2030-01-01 12:14:59", "2030-01-01 12:00:00"),
    ("0 3 * * *", "2030-01-01 02:59:00", "2029-12-31 03:00:00"),
    ("0 3 * * *", "2030-01-01 03:00:00", "2030-01-01 03:00:00"),
    ("0 0 31 * *", "2030-03-30 00:00:00", "2030-01-31 00:00:00"),
    ("0 0 29 2 *", "2030-01-01 00:00:00", "2028-02-29 00:00:00"),
    ("0 0 29 2 *", "2104-02-28 00:00:00", "2096-02-29 00:00:00"),
    ("0 9 * * 1", "2030-01-06 00:00:00", "2029-12-31 09:00:00"),
    ("0 0 13 * 5", "2030-01-12 00:00:00", "2030-01-11 00:00:00"),
    ("5,35 8-10 * * *", "2030-01-02 08:04:00", "2030-01-01 10:35:00"),
]


@pytest.mark.parametrize(("expression", "before", "expected"), PREVIOUS)
def test_previous_at_or_before(expression: str, before: str, expected: str) -> None:
    result = previous_at_or_before(expression, at(before))
    assert result == at(expected)
    assert result.tzinfo is UTC


def test_next_and_previous_agree_on_a_walk() -> None:
    """Going forward then back lands on the same due times, across a leap day and a year end."""
    for expression in ("*/7 3-5 * * *", "0 0 29 2 *", "15 4 31 * *", "0 0 * * 1,3"):
        moment = at("2027-12-30 00:00:00")
        seen = []
        for _ in range(12):
            moment = next_after(expression, moment)
            seen.append(moment)
        for earlier, later in pairwise(seen):
            assert previous_at_or_before(expression, later - timedelta(minutes=1)) == earlier
            assert next_after(expression, earlier) == later


def test_a_time_with_another_offset_is_read_as_the_same_instant() -> None:
    plus_two = datetime(2030, 1, 1, 14, 0, tzinfo=timezone(timedelta(hours=2)))  # 12:00 UTC
    assert next_after("*/30 * * * *", plus_two) == at("2030-01-01 12:30:00")


@pytest.mark.parametrize(
    "bad",
    [
        datetime(2030, 1, 1, 12, 0),  # naive
        "2030-01-01",
        None,
        12,
    ],
)
def test_a_time_that_is_not_an_aware_datetime_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        next_after("* * * * *", bad)
    with pytest.raises(ValueError, match="timezone-aware"):
        previous_at_or_before("* * * * *", bad)


INVALID = [
    "",
    " ",
    "* * * *",
    "* * * * * *",
    "60 * * * *",
    "* 24 * * *",
    "* * 0 * *",
    "* * 32 * *",
    "* * * 0 *",
    "* * * 13 *",
    "* * * * 8",
    "*/0 * * * *",
    "5-1 * * * *",
    "a * * * *",
    "*/ * * * *",
    "1,,2 * * * *",
    "1, * * * *",
    ",1 * * * *",
    "1- * * * *",
    "-1 * * * *",
    "5/15 * * * *",  # a step needs * or a range
    "@daily",
    "* * * jan *",
    "* * * * mon",
    "*/1000 * * * *",
    "0 0 30 2 *",  # never due
    "0 0 31 4,6,9,11 *",
    "0 0 31 2 *",
    "\uff11 * * * *",  # a fullwidth digit
    "0\u00a00 * * * *",  # a no-break space is not a separator
    "0 0 * * *\n",
    "x" * 300,
    "*/15 * * * * # comment",
    "? * * * *",
    "L * * * *",
    "1-2-3 * * * *",
    "*/5/5 * * * *",
]


@pytest.mark.parametrize("bad", INVALID)
def test_invalid_expressions_are_refused_with_fixed_text(bad: str) -> None:
    with pytest.raises(InvalidCron) as info:
        next_after(bad, at("2030-01-01 00:00:00"))
    assert bad.strip() == "" or bad not in str(info.value)
    with pytest.raises(InvalidCron):
        cron_calc.parse(bad)


@pytest.mark.parametrize("bad", [None, 5, b"* * * * *", ["* * * * *"]])
def test_an_expression_must_be_a_str(bad: Any) -> None:
    with pytest.raises(InvalidCron):
        cron_calc.parse(bad)


def test_a_str_subclass_is_refused() -> None:
    class Cron(str):
        pass

    with pytest.raises(InvalidCron):
        cron_calc.parse(Cron("* * * * *"))


def test_extra_ascii_spaces_and_tabs_between_fields_are_accepted() -> None:
    assert next_after("  0\t 3   * * *  ", at("2030-01-01 00:00:00")) == at("2030-01-01 03:00:00")


def test_the_range_edges_of_every_field_are_accepted() -> None:
    cron_calc.parse("0-59 0-23 1-31 1-12 0-7")
    cron_calc.parse("59 23 31 12 7")
    cron_calc.parse("0 0 29 2 *")


def test_the_edge_of_the_datetime_range_fails_closed() -> None:
    with pytest.raises(InvalidCron):
        next_after("* * * * *", datetime(9999, 12, 31, 23, 59, tzinfo=UTC))
    with pytest.raises(InvalidCron):
        previous_at_or_before("0 0 2 1 *", datetime(1, 1, 1, 0, 0, tzinfo=UTC))


GAPS = [
    ("* * * * *", timedelta(minutes=1)),
    ("*/15 * * * *", timedelta(minutes=15)),
    ("0 3 * * *", timedelta(days=1)),
    ("0 3 * * 1", timedelta(days=7)),
    ("0 0 1 * *", timedelta(days=31)),  # the longest month
    ("0 0 1 1 *", timedelta(days=365)),
    ("0 0 29 2 *", timedelta(days=366)),  # no due time in the year: the whole span
    ("0,30 8 * * *", timedelta(hours=23, minutes=30)),
    ("0 0 * * 1-5", timedelta(days=3)),  # Friday to Monday
]


@pytest.mark.parametrize(("expression", "expected"), GAPS)
def test_longest_gap_over_a_year(expression: str, expected: timedelta) -> None:
    assert longest_gap(expression, at("2030-01-01 00:00:00")) == expected


def test_longest_gap_counts_a_leap_day() -> None:
    # 2032 has a February 29: a schedule on the 1st of every month still has 31 days at most.
    assert longest_gap("0 0 1 * *", at("2032-01-01 00:00:00")) == timedelta(days=31)
    # Daily in February only: the gap is from February 29, 2032 to February 1, 2033.
    assert longest_gap("0 0 * 2 *", at("2032-02-15 00:00:00")) == timedelta(days=338)
    # Leap days four years apart, and eight years apart across 2100, which is not a leap year.
    assert longest_gap("0 0 29 2 *", at("2030-01-01 00:00:00"), days=3000) == timedelta(days=1461)
    assert longest_gap("0 0 29 2 *", at("2096-01-01 00:00:00"), days=3500) == timedelta(
        days=2921
    )  # 2096-02-29 to 2104-02-29


@pytest.mark.parametrize(
    ("expression", "start", "expected"),
    [
        ("0 0,1 1 1 *", "2030-06-01", timedelta(days=364, hours=23)),
        ("0 0 1,2 1 *", "2030-06-01", timedelta(days=364)),
        ("0 0 * 2 *", "2030-06-01", timedelta(days=338)),
        ("0 0 29 2 *", "2032-01-01", timedelta(days=1461)),
    ],
)
def test_longest_gap_counts_the_gap_across_the_end_of_the_span(
    expression: str, start: str, expected: timedelta
) -> None:
    assert longest_gap(expression, at(f"{start} 00:00:00")) == expected


def test_longest_gap_of_a_minutely_schedule_does_not_walk_the_year() -> None:
    # Computed from days and times of day, not by stepping minute by minute: finishes at once.
    assert longest_gap("* * * * *", at("2030-06-15 12:34:56")) == timedelta(minutes=1)
