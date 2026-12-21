"""Criterion 8, pure part: intervals, back-off and ``Retry-After``."""

from datetime import UTC, datetime, timedelta, timezone

import pytest

from brain.connectors.web import politeness_calc
from brain.connectors.web.politeness_calc import backoff, interval, retry_after
from brain.core import connector_api

NOW = datetime(1994, 11, 6, 8, 49, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("minimum", "asked", "cap", "expected"),
    [
        (1, 0, 30, 1),
        (1, 5, 30, 5),
        (1, 99, 30, 30),
        (10, 5, 30, 10),
        (0, 0, 30, 0),
        (2, 99, 1, 2),
        (0, 99, 0, 0),
    ],
)
def test_interval_formula(minimum: float, asked: float, cap: float, expected: float) -> None:
    assert interval(minimum, asked, cap) == expected


def test_backoff_series_and_cap() -> None:
    assert [backoff(1, n) for n in range(1, 6)] == [1, 2, 4, 8, 16]
    assert [backoff(0, n) for n in range(1, 4)] == [1, 2, 4]
    assert [backoff(0.5, n) for n in range(1, 3)] == [1, 2]
    assert [backoff(10, n) for n in range(1, 4)] == [10, 20, 40]
    assert backoff(100, 3) == 300
    assert backoff(1, 9) == 256
    assert backoff(1, 10) == politeness_calc.MAX_BACKOFF_SECONDS == 300
    assert backoff(1, 10_000) == 300


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "1"])
def test_backoff_needs_a_positive_int(bad: object) -> None:
    with pytest.raises(connector_api.InvalidValue):
        backoff(1, bad)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("0", 0.0), ("1", 1.0), ("120", 120.0), ("0000000007", 7.0), ("9999999999", 9999999999.0)],
)
def test_delta_seconds(value: str, seconds: float) -> None:
    assert retry_after(value, NOW) == seconds


def test_imf_fixdate() -> None:
    # the RFC 9110 section 5.6.7 example date, 37 seconds after the start of NOW's minute
    assert retry_after("Sun, 06 Nov 1994 08:49:37 GMT", NOW) == 37.0
    assert retry_after("Sun, 06 Nov 1994 08:49:37 GMT", NOW - timedelta(seconds=90)) == 127.0
    assert retry_after("Sun, 06 Nov 1994 08:49:00 GMT", NOW) == 0.0


def test_a_date_in_the_past_is_zero() -> None:
    assert retry_after("Sun, 06 Nov 1994 08:49:37 GMT", NOW + timedelta(days=3)) == 0.0


@pytest.mark.parametrize(
    "value",
    [
        "",
        " 5",
        "5 ",
        "-5",
        "+5",
        "5.5",
        "1e3",
        "12345678901",  # eleven digits
        "5 6",
        "5, 6",
        "\u0665",
        "Sunday, 06-Nov-94 08:49:37 GMT",  # obsolete RFC 850 form
        "Sun Nov  6 08:49:37 1994",  # obsolete asctime form
        "Sun, 06 Nov 1994 08:49:37 UTC",
        "Sun, 06 Nov 1994 08:49:37 +0000",
        "Sun, 6 Nov 1994 08:49:37 GMT",
        "Sun,  06 Nov 1994 08:49:37 GMT",
        "sun, 06 Nov 1994 08:49:37 GMT",
        "Sun, 06 nov 1994 08:49:37 GMT",
        "Mon, 06 Nov 1994 08:49:37 GMT",  # 6 Nov 1994 was a Sunday
        "Sun, 31 Nov 1994 08:49:37 GMT",  # no such date
        "Sun, 06 Nov 1994 24:49:37 GMT",
        "Sun, 06 Nov 1994 08:60:37 GMT",
        "Sun, 06 Nov 1994 08:49:60 GMT",
        "Sun, 06 Nov 0000 08:49:37 GMT",
        "Sun, 06 Nov 1994 08:49:37 GMT, Sun, 06 Nov 1994 08:49:37 GMT",
        "Sun, 06 Nov 1994 08:49:37\u00a0GMT",
    ],
)
def test_refused_forms(value: str) -> None:
    assert retry_after(value, NOW) is None


def test_inputs_are_checked() -> None:
    with pytest.raises(connector_api.InvalidValue):
        retry_after(5, NOW)  # type: ignore[arg-type]
    with pytest.raises(connector_api.InvalidValue):
        retry_after("5", datetime(2026, 1, 1))
    other = timezone(timedelta(hours=2))
    assert (
        retry_after("Sun, 06 Nov 1994 08:49:37 GMT", datetime(1994, 11, 6, 10, 49, 0, tzinfo=other))
        == 37.0
    )


def test_constants() -> None:
    assert (
        politeness_calc.MAX_ATTEMPTS,
        politeness_calc.MAX_CONSECUTIVE_BACKOFFS,
        politeness_calc.MAX_RETRY_AFTER_SECONDS,
    ) == (3, 5, 300)
