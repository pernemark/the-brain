"""Criterion 5: robots.txt per origin, on the replay fetcher (synthetic sites under ``.test``)."""

import asyncio
import itertools
from datetime import timedelta

import pytest

from brain.connectors.web.robots_policy import MAX_ROBOTS_BYTES
from brain.connectors.web.site_rules import MAX_ORIGINS, ROBOTS_PASS_BYTES, ROBOTS_TTL
from brain.core import connector_api
from brain.testing.fake_fetch import Exchange

from .site_support import SITE, Rig, ok, rig, robots, status, url

pytestmark = pytest.mark.anyio

PAGE = url(f"{SITE}/page")
PRIVATE = url(f"{SITE}/private/x")
BODY = b"User-agent: *\nDisallow: /private/\n"


async def verdicts(r: Rig, *urls: str) -> list[str | None]:
    for target in urls:
        await r.rules.load(url(target))
    return [r.rules.check(url(target)) for target in urls]


async def test_2xx_parses_the_body() -> None:
    r = rig([robots(BODY)])
    assert await verdicts(r, f"{SITE}/page", f"{SITE}/private/x") == [None, "robots_disallowed"]


@pytest.mark.parametrize("code", [404, 410, 400, 402, 405, 408, 418, 451])
async def test_other_4xx_means_nothing_is_disallowed(code: int) -> None:
    r = rig([status(f"{SITE}/robots.txt", code)])
    assert await verdicts(r, f"{SITE}/page", f"{SITE}/private/x") == [None, None]


@pytest.mark.parametrize("code", [401, 403])
async def test_401_and_403_mean_complete_disallow(code: int) -> None:
    r = rig([status(f"{SITE}/robots.txt", code)])
    assert await verdicts(r, f"{SITE}/page", f"{SITE}/private/x") == ["robots_disallowed"] * 2


@pytest.mark.parametrize("code", [429, 500, 502, 503, 504, 599])
async def test_429_and_5xx_mean_complete_disallow_unreachable(code: int) -> None:
    r = rig([status(f"{SITE}/robots.txt", code, times=3)])
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]


async def test_a_3xx_returned_unfollowed_is_unreachable() -> None:
    r = rig([status(f"{SITE}/robots.txt", 304)])
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]
    r = rig([status(f"{SITE}/robots.txt", 301)])  # no Location: the fetch layer hands it back
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]


async def test_fetch_errors_mean_complete_disallow_unreachable() -> None:
    from .site_support import ScriptedTransport

    for failure in (
        connector_api.FetchFailed("dns"),
        connector_api.FetchFailed("tls"),
        connector_api.FetchFailed("protocol"),
        connector_api.FetchRefused("address"),
    ):
        transport = ScriptedTransport([], failures=[failure] * 3)
        r = rig([robots(BODY)], transport=transport)
        assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"], failure


async def test_a_refused_target_means_unreachable() -> None:
    r = rig(
        [ok("http://127.0.0.1/robots.txt", BODY)],
        crawl={"seeds": [{"url": "http://127.0.0.1/"}], "include": [{"host": "127.0.0.1"}]},
    )
    assert await verdicts(r, "http://127.0.0.1/page") == ["robots_unreachable"]
    assert r.asked() == []


async def test_a_body_over_the_limit_means_unreachable() -> None:
    r = rig([robots(b"User-agent: *\n" + b"#" * (512 * 1024))])
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]


async def test_the_item_limit_of_the_source_lowers_the_robots_limit() -> None:
    r = rig([robots(BODY)])
    r.rules._source = _with_item_limit(r, 10)
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]


def _with_item_limit(r: Rig, size: int) -> connector_api.Source:
    from dataclasses import replace

    source = r.rules._source
    return replace(source, limits=connector_api.SourceLimits(max_item_bytes=size))


async def test_an_unusable_file_means_unreachable() -> None:
    body = b"User-agent: a\n" + b"".join(b"Disallow: /%d\n" % n for n in range(20_001))
    r = rig([robots(body)])
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]


async def test_redirect_to_another_host_applies_its_rules_to_the_first_origin() -> None:
    first = f"{SITE}/robots.txt"
    elsewhere = "https://cdn.site.test/robots.txt"
    r = rig(
        [
            status(first, 301, (("Location", elsewhere),)),
            robots(BODY, "https://cdn.site.test"),
        ],
        crawl={"include": [{"host": "site.test", "subdomains": True}]},
    )
    assert await verdicts(r, f"{SITE}/page", f"{SITE}/private/x") == [None, "robots_disallowed"]
    assert r.asked() == [first, elsewhere]


async def test_a_redirect_chain_of_six_is_refused_by_the_limit_of_five() -> None:
    hops = [f"{SITE}/robots.txt", *(f"{SITE}/r{n}" for n in range(1, 7))]
    chain = [status(a, 302, (("Location", b),)) for a, b in itertools.pairwise(hops)]
    r = rig([*[*chain, robots(BODY)][:-1], ok(hops[-1], BODY)])
    assert await verdicts(r, f"{SITE}/page") == ["robots_unreachable"]
    five = hops[:-1]
    chain5 = [status(a, 302, (("Location", b),)) for a, b in itertools.pairwise(five)]
    r = rig([*chain5, ok(five[-1], BODY)])
    assert await verdicts(r, f"{SITE}/page", f"{SITE}/private/x") == [None, "robots_disallowed"]


async def test_one_fetch_per_origin_per_pass_and_a_second_after_the_ttl() -> None:
    r = rig([robots(BODY), robots(BODY)])
    for _ in range(3):
        await r.rules.load(PAGE)
        await r.rules.load(PRIVATE)
    assert r.asked() == [f"{SITE}/robots.txt"]
    r.clock.wall += ROBOTS_TTL - timedelta(seconds=1)
    await r.rules.load(PAGE)
    assert len(r.asked()) == 1
    r.clock.wall += timedelta(seconds=1)
    await r.rules.load(PAGE)
    assert len(r.asked()) == 2
    assert r.rules.check(PRIVATE) == "robots_disallowed"


async def test_concurrent_loads_of_one_origin_fetch_once() -> None:
    r = rig([robots(BODY)])
    await asyncio.gather(*(r.rules.load(PAGE) for _ in range(5)))
    assert len(r.asked()) == 1


async def test_a_refresh_replaces_the_rules() -> None:
    r = rig([robots(BODY), robots(b"User-agent: *\nDisallow: /page\n")])
    await r.rules.load(PAGE)
    assert r.rules.check(PAGE) is None
    r.clock.wall += ROBOTS_TTL
    await r.rules.load(PAGE)
    assert r.rules.check(PAGE) == "robots_disallowed"


def many_hosts(count: int) -> tuple[list[Exchange], list[str]]:
    hosts = [f"https://h{n}.site.test" for n in range(count)]
    return [status(f"{host}/robots.txt", 404) for host in hosts], hosts


async def test_the_origin_budget_at_200_and_201() -> None:
    exchanges, hosts = many_hosts(MAX_ORIGINS + 1)
    r = rig(exchanges, crawl={"include": [{"host": "site.test", "subdomains": True}]})
    for host in hosts[:MAX_ORIGINS]:
        await r.rules.load(url(f"{host}/p"))
        assert r.rules.check(url(f"{host}/p")) is None
    assert len(r.asked()) == MAX_ORIGINS
    last = url(f"{hosts[MAX_ORIGINS]}/p")
    await r.rules.load(last)
    assert r.rules.check(last) == "origin_limit"
    assert len(r.asked()) == MAX_ORIGINS  # the 201st origin was not fetched
    await r.rules.load(url(f"{hosts[0]}/p"))  # a loaded origin is still served
    assert r.rules.check(url(f"{hosts[0]}/p")) is None


def padded(size: int) -> bytes:
    """A robots.txt body of exactly ``size`` bytes that disallows ``/private/``."""
    head = BODY
    return head + b"#" * (size - len(head) - 1) + b"\n"


async def robots_budget(last: int) -> tuple[Rig, list[str | None]]:
    """1000 bytes at the first origin, seven bodies at ``MAX_ROBOTS_BYTES``, ``last`` bytes at
    the ninth origin, and a tenth tiny body."""
    hosts = [f"https://h{n}.site.test" for n in range(10)]
    sizes = [1000] + [MAX_ROBOTS_BYTES] * 7 + [last, 100]
    r = rig(
        [robots(padded(size), host) for size, host in zip(sizes, hosts, strict=True)],
        crawl={"include": [{"host": "site.test", "subdomains": True}]},
    )
    seen: list[str | None] = []
    for host in hosts:
        await r.rules.load(url(f"{host}/private/x"))
        seen.append(r.rules.check(url(f"{host}/private/x")))
    return r, seen


async def test_the_robots_pass_budget_at_its_bound() -> None:
    """M04-4 decision 9: the bodies parsed in a pass add up to exactly ``ROBOTS_PASS_BYTES``."""
    assert ROBOTS_PASS_BYTES == 4 * 1024 * 1024
    r, seen = await robots_budget(ROBOTS_PASS_BYTES - 1000 - 7 * MAX_ROBOTS_BYTES)
    assert seen[:9] == ["robots_disallowed"] * 9
    assert seen[9] == "origin_limit"  # nothing remains: even 100 bytes would pass it
    assert len(r.asked()) == 10  # a body over the budget is fetched, then dropped unparsed


async def test_the_robots_pass_budget_one_byte_past() -> None:
    _r, seen = await robots_budget(ROBOTS_PASS_BYTES - 1000 - 7 * MAX_ROBOTS_BYTES + 1)
    assert seen[:8] == ["robots_disallowed"] * 8
    assert seen[8:] == ["origin_limit", "robots_disallowed"]  # 100 bytes still fit


async def test_an_out_of_scope_url_is_never_fetched() -> None:
    r = rig([robots(BODY, "https://elsewhere.test")])
    other = url("https://elsewhere.test/page")
    await r.rules.load(other)
    assert r.asked() == []
    with pytest.raises(connector_api.InvalidValue):
        r.rules.check(other)
    excluded = rig([robots(BODY)], crawl={"exclude": [{"path_prefix": "/private/"}]})
    await excluded.rules.load(PRIVATE)
    assert excluded.asked() == []


async def test_check_on_an_unloaded_origin_raises() -> None:
    r = rig([robots(BODY)])
    with pytest.raises(connector_api.InvalidValue):
        r.rules.check(PAGE)
    with pytest.raises(connector_api.InvalidValue):
        r.rules.check("https://site.test/page")  # type: ignore[arg-type]


async def test_http_https_and_ports_are_separate_origins() -> None:
    r = rig(
        [
            robots(BODY),
            robots(b"User-agent: *\nDisallow: /page\n", "http://site.test"),
            robots(b"User-agent: *\nDisallow: /\n", "https://site.test:8443"),
        ],
        ports=(8443,),
        crawl={"include": [{"host": "site.test"}, {"host": "site.test", "port": 8443}]},
    )
    pages = [f"{SITE}/page", "http://site.test/page", "https://site.test:8443/page"]
    assert await verdicts(r, *pages) == [None, "robots_disallowed", "robots_disallowed"]
    assert len(r.asked()) == 3


async def test_the_crawl_delay_is_the_largest_capped_one_of_the_hosts_origins() -> None:
    r = rig(
        [
            robots(b"User-agent: *\nCrawl-delay: 5\n"),
            robots(b"User-agent: brain\nCrawl-delay: 900\n", "http://site.test"),
        ],
        site={"max_crawl_delay_seconds": 30},
    )
    await r.rules.load(PAGE)
    assert r.rules.crawl_delay("site.test") == 5.0
    await r.rules.load(url("http://site.test/page"))
    assert r.rules.crawl_delay("site.test") == 30.0
    assert r.rules.crawl_delay("other.test") == 0.0


async def test_a_failed_robots_has_no_crawl_delay_and_the_token_selects_the_group() -> None:
    r = rig(
        [robots(b"User-agent: brainy\nDisallow: /\n\nUser-agent: brain\nDisallow: /private/\n")]
    )
    await r.rules.load(PAGE)
    assert r.rules.check(PAGE) is None
    assert r.rules.check(PRIVATE) == "robots_disallowed"
    assert r.rules.crawl_delay("site.test") == 0.0


async def test_sitemap_lines_of_an_origin() -> None:
    r = rig([robots(b"Sitemap: https://site.test/a.xml\nUser-agent: *\nSitemap: /b.xml\n")])
    await r.rules.load(PAGE)
    assert r.rules.sitemaps(PAGE) == ("https://site.test/a.xml", "/b.xml")
    assert r.rules.sitemaps(url("https://elsewhere.test/")) == ()


async def test_cancellation_is_not_swallowed() -> None:
    r = rig([robots(BODY)])
    block = asyncio.Event()

    async def hang(*args: object, **kwargs: object) -> None:
        await block.wait()

    r.polite.get = hang  # type: ignore[assignment]
    task = asyncio.ensure_future(r.rules.load(PAGE))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_bug_in_the_fetcher_propagates() -> None:
    r = rig([robots(BODY)])

    async def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("bug")

    r.polite.get = broken  # type: ignore[assignment]
    with pytest.raises(RuntimeError):
        await r.rules.load(PAGE)
