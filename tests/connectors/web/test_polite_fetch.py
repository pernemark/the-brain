"""Criterion 8, async part: the polite fetcher on the replay fetcher, a fake clock and a recording
``sleep`` (no real waiting, no socket)."""

import asyncio

import pytest

from brain.connectors.web.polite_fetch import HostUnavailable
from brain.core import connector_api
from brain.testing.fake_fetch import Exchange

from .site_support import SITE, FakeClock, Rig, ScriptedTransport, ok, rig, robots, status, url

pytestmark = pytest.mark.anyio

A, B = f"{SITE}/a", f"{SITE}/b"


def polite_rig(
    exchanges: list[Exchange],
    *,
    transport: ScriptedTransport | None = None,
    delay: float = 0,
    cap: float = 30,
    asked: float = 0,
) -> Rig:
    r = rig(
        exchanges,
        transport=transport,
        site={"min_delay_seconds": delay, "max_crawl_delay_seconds": cap},
    )
    r.polite._crawl_delay = lambda host: asked
    return r


def retry_after(code: int, value: str) -> tuple[Exchange, ...]:
    return (status(A, code, (("Retry-After", value),)),)


async def test_two_requests_to_one_host_are_spaced_by_the_minimum_delay() -> None:
    r = polite_rig([ok(A), ok(B)], delay=2)
    await r.polite.get(url(A))
    assert r.clock.slept == []  # the first request to a host does not wait
    await r.polite.get(url(B))
    assert r.clock.slept == [2.0]


async def test_spaced_by_a_robots_crawl_delay() -> None:
    r = polite_rig([ok(A), ok(B)], delay=1, asked=5)
    await r.polite.get(url(A))
    await r.polite.get(url(B))
    assert r.clock.slept == [5.0]


async def test_the_first_request_after_robots_txt_waits_its_crawl_delay() -> None:
    """M04-4 amendment of 2026-12-21: the interval is computed when the next request waits, so a
    ``Crawl-delay`` parsed from the robots.txt just fetched is not skipped once."""
    r = rig(
        [robots("User-agent: *\nCrawl-delay: 7\n"), ok(A), ok(B)],
        site={"min_delay_seconds": 1},
    )
    await r.rules.load(url(A))
    await r.polite.get(url(A))
    await r.polite.get(url(B))
    assert r.asked() == [f"{SITE}/robots.txt", A, B]
    assert r.clock.slept == [7.0, 7.0]


async def test_a_back_off_wait_longer_than_the_interval_is_kept() -> None:
    r = polite_rig([*retry_after(503, "20"), ok(A)], delay=1, asked=5)
    await r.polite.get(url(A))
    assert r.clock.slept == [20.0]


async def test_a_crawl_delay_above_the_cap_is_capped() -> None:
    r = polite_rig([ok(A), ok(B)], delay=1, asked=500, cap=30)
    await r.polite.get(url(A))
    await r.polite.get(url(B))
    assert r.clock.slept == [30.0]


async def test_the_interval_runs_from_the_end_of_the_previous_request() -> None:
    clock_holder: list[FakeClock] = []
    transport = ScriptedTransport(
        [], on_send=lambda: setattr(clock_holder[0], "now", clock_holder[0].now + 0.5)
    )
    r = polite_rig([ok(A), ok(B)], transport=transport, delay=2)
    clock_holder.append(r.clock)
    await r.polite.get(url(A))
    await r.polite.get(url(B))
    assert r.clock.slept == [2.0]  # measured from the end: not 1.5


async def test_two_hosts_do_not_wait_for_each_other() -> None:
    other = "https://other.test/x"
    r = polite_rig([ok(A), ok(other)], delay=3)
    await r.polite.get(url(A))
    await r.polite.get(url(other))
    assert r.clock.slept == []


async def test_politeness_is_per_host_not_per_origin() -> None:
    r = polite_rig([ok(A), ok("http://site.test/a")], delay=2)
    for address in (A, "http://site.test/a"):
        await r.polite.get(url(address))
    assert r.clock.slept == [2.0]


async def test_one_request_in_flight_per_host() -> None:
    transport = ScriptedTransport([])
    r = polite_rig([ok(A, times=4), ok("https://other.test/a")], transport=transport)
    same = [r.polite.get(url(A)) for _ in range(3)]
    await asyncio.gather(*same)
    assert transport.max_in_flight == 1
    transport.max_in_flight = 0
    await asyncio.gather(r.polite.get(url(A)), r.polite.get(url("https://other.test/a")))
    assert transport.max_in_flight == 2


async def test_503_with_retry_after_waits_and_retries() -> None:
    r = polite_rig([*retry_after(503, "2"), ok(A)])
    response = await r.polite.get(url(A))
    assert response.status == 200
    assert r.clock.slept == [2.0]


async def test_retry_after_as_a_date() -> None:
    r = polite_rig([status(A, 429, (("Retry-After", "Thu, 01 Jan 2026 00:00:07 GMT"),)), ok(A)])
    assert (await r.polite.get(url(A))).status == 200
    assert r.clock.slept == [7.0]


async def test_an_invalid_retry_after_falls_back_to_the_exponential_wait() -> None:
    r = polite_rig([*retry_after(503, "soon"), *retry_after(503, "-1"), ok(A)])
    assert (await r.polite.get(url(A))).status == 200
    assert r.clock.slept == [1.0, 2.0]


async def test_429_three_times_returns_the_third_response() -> None:
    r = polite_rig([status(A, 429, times=3)])
    response = await r.polite.get(url(A))
    assert response.status == 429
    assert len(r.asked()) == 3
    assert r.clock.slept == [1.0, 2.0]


async def test_five_consecutive_back_offs_give_the_host_up() -> None:
    r = polite_rig([status(A, 429, times=3), status(B, 503, times=3)])
    assert (await r.polite.get(url(A))).status == 429  # three events
    with pytest.raises(HostUnavailable) as info:
        await r.polite.get(url(B))  # the fifth event
    assert len(r.asked()) == 5
    assert info.value.reason == "host_unavailable"
    assert isinstance(info.value, connector_api.ConnectorError)
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(A))
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(f"{SITE}/never"))
    assert len(r.asked()) == 5  # no further request


async def test_the_other_hosts_are_not_given_up() -> None:
    r = polite_rig([status(A, 429, times=3), status(B, 429, times=3), ok("https://other.test/")])
    await r.polite.get(url(A))
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(B))
    assert (await r.polite.get(url("https://other.test/"))).status == 200


async def test_retry_after_past_the_cap_gives_the_host_up_at_once() -> None:
    r = polite_rig([*retry_after(503, "301"), ok(A)])
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(A))
    assert len(r.asked()) == 1
    assert r.clock.slept == []
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(B))


async def test_retry_after_at_the_cap_is_waited() -> None:
    r = polite_rig([*retry_after(503, "300"), ok(A)])
    assert (await r.polite.get(url(A))).status == 200
    assert r.clock.slept == [300.0]


async def test_a_timeout_is_retried() -> None:
    transport = ScriptedTransport([], failures=[connector_api.FetchFailed("timeout")])
    r = polite_rig([ok(A)], transport=transport)
    assert (await r.polite.get(url(A))).status == 200
    assert transport.calls == 2
    assert r.clock.slept == [1.0]


async def test_a_connect_failure_is_retried_and_the_last_error_is_raised() -> None:
    failures: list[Exception] = [connector_api.FetchFailed("connect") for _ in range(3)]
    transport = ScriptedTransport([], failures=failures)
    r = polite_rig([ok(A)], transport=transport)
    with pytest.raises(connector_api.FetchFailed) as info:
        await r.polite.get(url(A))
    assert info.value.reason == "connect"
    assert transport.calls == 3


async def test_other_failures_are_raised_at_once() -> None:
    for reason in ("dns", "tls", "protocol"):
        transport = ScriptedTransport([], failures=[connector_api.FetchFailed(reason)])
        r = polite_rig([ok(A)], transport=transport)
        with pytest.raises(connector_api.FetchFailed) as info:
            await r.polite.get(url(A))
        assert info.value.reason == reason
        assert transport.calls == 1


async def test_a_refused_request_is_not_retried_and_not_counted() -> None:
    r = polite_rig([status(A, 429, times=3), ok("http://127.0.0.1/")])
    await r.polite.get(url(A))
    for _ in range(3):
        with pytest.raises(connector_api.FetchRefused):
            await r.polite.get(url("http://127.0.0.1/"))
    # the count (3) did not move: two more events are needed to give up
    assert r.clock.slept == [1.0, 2.0]


async def test_too_large_is_raised_at_once() -> None:
    r = polite_rig([ok(A, b"x" * 100)])
    with pytest.raises(connector_api.ResponseTooLarge):
        await r.polite.get(url(A), max_bytes=10)
    assert len(r.asked()) == 1


async def test_a_good_response_resets_the_count() -> None:
    r = polite_rig([status(A, 429, times=3), ok(B), status(f"{SITE}/c", 429, times=3)])
    assert (await r.polite.get(url(A))).status == 429
    assert (await r.polite.get(url(B))).status == 200
    assert (await r.polite.get(url(f"{SITE}/c"))).status == 429  # not given up: the count restarted


async def test_a_404_is_not_a_back_off() -> None:
    r = polite_rig([status(A, 404)])
    assert (await r.polite.get(url(A))).status == 404
    assert len(r.asked()) == 1


async def test_a_cancelled_caller_releases_the_hosts_lock() -> None:
    r = polite_rig([ok(A), ok(B), ok(f"{SITE}/c")], delay=2)
    await r.polite.get(url(A))
    block = asyncio.Event()
    first = True
    real = r.clock.sleep

    async def sleep(seconds: float) -> None:
        nonlocal first
        if first:
            first = False
            await block.wait()  # never set: the first waiter is cancelled
        await real(seconds)

    r.polite._sleep = sleep
    task = asyncio.ensure_future(r.polite.get(url(B)))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    done = await asyncio.wait_for(r.polite.get(url(f"{SITE}/c")), timeout=2)
    assert done.status == 200


async def test_the_url_must_be_a_weburl() -> None:
    r = polite_rig([ok(A)])
    with pytest.raises(connector_api.InvalidValue):
        await r.polite.get(A)  # type: ignore[arg-type]


def test_host_unavailable_has_fixed_text() -> None:
    error = HostUnavailable()
    assert str(error) == "the host is unavailable for the rest of this pass"
    assert error.args == (str(error),)


async def test_the_state_of_a_host_can_be_asked_for() -> None:
    """M12-53: the back-offs in a row, set back by an answer, and whether the host is given up."""
    r = polite_rig([status(A, 503, times=3), ok(B), status(A, 503, times=5)])
    host = url(A).host
    assert (r.polite.backoffs(host), r.polite.given_up(host)) == (0, False)
    await r.polite.get(url(A))
    assert (r.polite.backoffs(host), r.polite.given_up(host)) == (3, False)
    assert r.polite.backoffs("other.test") == 0
    await r.polite.get(url(B))
    assert (r.polite.backoffs(host), r.polite.given_up(host)) == (0, False)
    await r.polite.get(url(A))
    with pytest.raises(HostUnavailable):
        await r.polite.get(url(A))
    assert r.polite.given_up(host)
    assert not r.polite.given_up("other.test")
