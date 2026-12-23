"""``Retry-After`` as a wait (M06-9 criterion 1, decisions 2 and 4). Synthetic values, no I/O."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from brain.connectors.confluence.retry_after_policy import retry_after, sleep_seconds

NOW = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)  # a Sunday
AHEAD = "Sun, 01 Mar 2026 12:01:30 GMT"
SAME = "Sun, 01 Mar 2026 12:00:00 GMT"
PAST = "Sat, 28 Feb 2026 23:59:59 GMT"
DAY_OFF = "Mon, 02 Mar 2026 12:00:00 GMT"


@pytest.mark.parametrize(
    ("value", "wait"),
    [("0", 0), ("1", 1), ("007", 7), ("3600", 3600), ("9999999999", 9_999_999_999)],
)
def test_seconds(value: str, wait: int) -> None:
    assert retry_after((value,), (), NOW) == wait
    assert retry_after((value,), (DAY_OFF,), NOW) == wait


@pytest.mark.parametrize(
    "dates",
    [(), (SAME,), ("yesterday",), ("Mon, 01 Mar 2026 12:00:00 GMT",), (DAY_OFF, DAY_OFF)],
    ids=["none", "valid", "not a date", "wrong day name", "repeated"],
)
@pytest.mark.parametrize(("value", "wait"), [(AHEAD, 90), (SAME, 0), (PAST, 0)])
def test_a_date(value: str, wait: int, dates: tuple[str, ...]) -> None:
    """Without one valid ``Date`` the connector's clock counts; here both say the same."""
    assert retry_after((value,), dates, NOW) == wait


@pytest.mark.parametrize("off", [timedelta(days=1), timedelta(days=-1)])
def test_a_source_clock_a_day_off(off: timedelta) -> None:
    """Mutation: compare with the platform's clock although ``Date`` is valid."""
    assert retry_after((AHEAD,), (SAME,), NOW + off) == 90


def test_a_part_of_a_second_is_rounded_up() -> None:
    """Mutation: round down."""
    assert retry_after((AHEAD,), (), NOW + timedelta(milliseconds=1)) == 90
    assert retry_after((AHEAD,), (), NOW + timedelta(milliseconds=999)) == 90
    assert retry_after((AHEAD,), (), NOW + timedelta(seconds=1)) == 89
    assert retry_after((SAME,), (), NOW - timedelta(microseconds=1)) == 1


@pytest.mark.parametrize(
    "values",
    [
        (),
        ("",),
        ("+5",),
        ("-5",),
        ("1.5",),
        ("5 ",),
        ("5\n",),
        ("5, 5",),
        ("12345678901",),
        ("\u0665",),
        ("\u00b2",),
        ("5", "5"),
        (AHEAD, AHEAD),
        ("Mon, 01 Mar 2026 12:01:30 GMT",),
        ("Sunday, 01-Mar-26 12:01:30 GMT",),
        ("Sun Mar  1 12:01:30 2026",),
        ("Sun, 1 Mar 2026 12:01:30 GMT",),
        ("Sun, 01 Mar 2026 12:01:30 UTC",),
        ("Sun, 01 Mar 2026 12:01:30 +0000",),
        ("sun, 01 mar 2026 12:01:30 gmt",),
        ("Mon, 30 Feb 2026 12:01:30 GMT",),
        ("Sun, 01 Mar 2026 24:01:30 GMT",),
        ("Sun, 01 Mar 0000 12:01:30 GMT",),
        ("Sun, 0\u0661 Mar 2026 12:01:30 GMT",),
        (AHEAD + "\n",),
    ],
)
def test_anything_else_is_no_time(values: tuple[str, ...]) -> None:
    assert retry_after(values, (SAME,), NOW) is None
    assert retry_after(values, (), NOW) is None


@pytest.mark.parametrize(
    ("wait", "waits", "slept"),
    [(0, 0, 1), (1, 1, 1), (60, 2, 60), (61, 0, None), (1, 3, None), (None, 0, None)],
)
def test_sleep_bounds(wait: int | None, waits: int, slept: int | None) -> None:
    assert sleep_seconds(wait, waits) == slept
