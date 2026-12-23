"""M05-2 criterion 8: rate limits wait within a bound, then raise ``RateLimited``."""

from __future__ import annotations

import pytest

from brain.connectors.github import ApiObject, RateLimited
from brain.connectors.github.rate_policy import MAX_WAIT_SECONDS, MAX_WAITS, seconds, wait_seconds
from brain.core import connector_api
from brain.testing.fake_fetch import Exchange

from .rest_support import API, NOW, ok, rig

pytestmark = pytest.mark.anyio
REPO = f"{API}/repositories/1001"


def limited(status: int, headers: tuple[tuple[str, str], ...] = (), times: int = 1) -> Exchange:
    return Exchange("GET", REPO, status, headers, b"", times=times)


def exhausted(ahead: float) -> tuple[tuple[str, str], ...]:
    return (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + ahead))))


async def test_reset_30_seconds_ahead_sleeps_31_then_succeeds() -> None:
    built = rig([limited(403, exhausted(30)), ok(REPO)])
    found = await built.client.get_object(("repositories", 1001))
    assert isinstance(found, ApiObject)
    assert built.clock.sleeps == [31]
    assert len(built.transport.sent) == 2


async def test_reset_an_hour_ahead_raises_without_sleeping() -> None:
    built = rig([limited(403, exhausted(3600))])
    with pytest.raises(RateLimited) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.retry_after == 3601
    assert type(raised.value.retry_after) is int
    assert built.clock.sleeps == []
    assert type(raised.value) is connector_api.RateLimited  # the contract's own, not a subclass
    assert vars(raised.value) == {"retry_after": 3601}


async def test_retry_after_5_sleeps_5() -> None:
    built = rig([limited(429, (("Retry-After", "5"),)), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [5]


async def test_429_without_headers_sleeps_60() -> None:
    built = rig([limited(429), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [60]


async def test_wait_at_the_bound_is_slept_and_above_it_raises() -> None:
    built = rig([limited(429, (("Retry-After", str(MAX_WAIT_SECONDS)),)), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [MAX_WAIT_SECONDS]
    built = rig([limited(429, (("Retry-After", str(MAX_WAIT_SECONDS + 1)),))])
    with pytest.raises(RateLimited) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.retry_after == MAX_WAIT_SECONDS + 1
    assert built.clock.sleeps == []


async def test_third_wait_succeeds_and_fourth_answer_raises() -> None:
    built = rig([limited(429, times=MAX_WAITS), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [60] * MAX_WAITS
    built = rig([limited(429, times=MAX_WAITS + 1)])
    with pytest.raises(RateLimited) as raised:
        await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [60] * MAX_WAITS
    assert raised.value.retry_after == 60
    assert len(built.transport.sent) == MAX_WAITS + 1


async def test_waits_are_counted_per_call_across_pages() -> None:
    teams = f"{REPO}/teams?per_page=100"
    second = teams + "&page=2"
    built = rig(
        [
            Exchange("GET", teams, 429, (), b"", times=2),
            ok(teams, [{"id": 1}], (("Link", f'<{second}>; rel="next"'),)),
            Exchange("GET", second, 429, (), b"", times=2),
        ]
    )
    with pytest.raises(RateLimited):
        await built.client.get_listing(("repositories", 1001, "teams"))
    assert built.clock.sleeps == [60] * MAX_WAITS


@pytest.mark.parametrize("value", ["-1", "+5", "1e3", "1" * 13, "5 ", "", "0x10", "\uff15"])
async def test_unreadable_retry_after_counts_as_absent(value: str) -> None:
    assert seconds(value) is None
    built = rig([limited(429, (("Retry-After", value),)), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [60]


async def test_reset_in_the_past_waits_one_second() -> None:
    built = rig([limited(403, exhausted(-600)), ok(REPO)])
    await built.client.get_object(("repositories", 1001))
    assert built.clock.sleeps == [1]


def test_wait_rules() -> None:
    assert wait_seconds(remaining="0", reset="1030", retry_after=None, now=1000.0) == 31
    assert wait_seconds(remaining="0", reset="1030", retry_after=None, now=1000.5) == 31
    assert wait_seconds(remaining="0", reset="1000", retry_after="7", now=1000.0) == 1
    assert wait_seconds(remaining="0", reset=None, retry_after="7", now=1000.0) == 7
    assert wait_seconds(remaining="0", reset="bad", retry_after=None, now=1000.0) == 60
    assert wait_seconds(remaining="1", reset="1030", retry_after=None, now=1000.0) == 60
    assert seconds("999999999999") == 999_999_999_999


async def test_retry_after_is_capped_at_a_day() -> None:
    built = rig([limited(403, (("Retry-After", "999999999999"),))])
    with pytest.raises(RateLimited) as raised:
        await built.client.get_object(("repositories", 1001))
    assert raised.value.retry_after == 86_400


def test_wait_bounds_are_pinned() -> None:
    assert MAX_WAIT_SECONDS == 60
    assert MAX_WAITS == 3
