"""Reading ``Retry-After`` (M06-10 criterion 1). Pure; every value is invented."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from brain.connectors.jira.retry_after_policy import retry_after

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)  # a Sunday
SAME = "Sun, 01 Mar 2026 12:00:00 GMT"
AHEAD = "Sun, 01 Mar 2026 12:01:30 GMT"
PAST = "Sun, 01 Mar 2026 11:59:00 GMT"
DAY_OFF = "Mon, 02 Mar 2026 12:00:00 GMT"


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("0", 0), ("1", 1), ("3600", 3600), ("0060", 60), ("9999999999", 9_999_999_999)],
)
def test_seconds(value: str, seconds: int) -> None:
    assert retry_after((value,), (), NOW) == seconds
    assert retry_after((value,), (DAY_OFF,), NOW) == seconds


@pytest.mark.parametrize(
    "dates",
    [(), (SAME,), ("not a date",), ("Mon, 01 Mar 2026 10:00:00 GMT",), (PAST, PAST)],
    ids=["none", "valid", "wrong", "wrong day name", "repeated"],
)
def test_a_date(dates: tuple[str, ...]) -> None:
    assert retry_after((AHEAD,), dates, NOW) == 90
    assert retry_after((SAME,), dates, NOW) == 0
    assert retry_after((PAST,), dates, NOW) == 0


def test_a_source_clock_a_day_off_is_compared_with_itself() -> None:
    """Mutation: compare with the platform's clock although ``Date`` is valid."""
    until = "Mon, 02 Mar 2026 12:01:30 GMT"
    assert retry_after((until,), (DAY_OFF,), NOW) == 90
    assert retry_after((AHEAD,), (SAME,), NOW + timedelta(days=1)) == 90
    assert retry_after((AHEAD,), (SAME,), NOW - timedelta(days=1)) == 90
    assert retry_after((until,), (), NOW) == 86_490


def test_a_part_of_a_second_is_rounded_up() -> None:
    """Mutation: round the time down."""
    assert retry_after((AHEAD,), (), NOW + timedelta(milliseconds=1)) == 90
    assert retry_after((AHEAD,), (), NOW + timedelta(milliseconds=999)) == 90
    assert retry_after((AHEAD,), (), NOW + timedelta(seconds=1)) == 89
    assert retry_after((SAME,), (), NOW + timedelta(milliseconds=1)) == 0


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "-1",
        "+1",
        "1.5",
        "1e3",
        "1_000",
        " 60",
        "60 ",
        "60\n",
        "60, 60",
        "0x10",
        "10000000000",
        "99999999999",
        "\u0661\u0662",
        "\uff16\uff10",
        "\u00b2",
        "Mon, 01 Mar 2026 12:01:30 GMT",
        "sun, 01 mar 2026 12:01:30 gmt",
        "Sun, 1 Mar 2026 12:01:30 GMT",
        "Sun, 01 Mar 2026 12:01:30 UTC",
        "Sun, 01 Mar 2026 12:01:30 +0000",
        "Sun, 01 Mar 2026 12:01:30",
        "Sun, 01 Mar 2026 12:01:30 GMT ",
        "Sun, 01 Mar 2026 24:00:00 GMT",
        "Sun, 01 Mar 2026 12:60:00 GMT",
        "Mon, 30 Feb 2026 12:00:00 GMT",
        "Sun, 01 Mar 0000 12:00:00 GMT",
        "Sun, \u0660\u0661 Mar 2026 12:01:30 GMT",
        "Sunday, 01-Mar-26 12:01:30 GMT",
        "Sun Mar  1 12:01:30 2026",
        "2026-03-01T12:01:30Z",
    ],
)
def test_anything_else_is_no_time(value: str) -> None:
    assert retry_after((value,), (SAME,), NOW) is None


def test_the_header_is_given_exactly_once() -> None:
    assert retry_after((), (SAME,), NOW) is None
    assert retry_after(("60", "60"), (SAME,), NOW) is None
    assert retry_after((AHEAD, AHEAD), (SAME,), NOW) is None
