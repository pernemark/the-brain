"""Criterion 11: no robots, sitemap or header text reaches an error, a report, a key or a log."""

import logging

import pytest

from brain.connectors.web import frontier_calc, polite_fetch, sitemaps
from brain.connectors.web.frontier_calc import Frontier
from brain.connectors.web.polite_fetch import HostUnavailable
from brain.core import connector_api

from .site_support import SITE, Rig, ok, rig, robots, status, url, urlset, xml

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-ROBOTS"


def clean_error(error: BaseException | None) -> None:
    seen = 0
    while error is not None and seen < 10:
        shown = str(error) + repr(error) + repr(error.args)
        assert CANARY not in shown, type(error).__name__
        error = error.__cause__ or error.__context__
        seen += 1


async def drive(
    r: Rig, caplog: pytest.LogCaptureFixture, *, check: str | None = None
) -> tuple[Frontier, sitemaps.SitemapReport]:
    """Load the seed's robots.txt, offer the seed and read the sitemaps; return what leaves."""
    caplog.set_level(logging.DEBUG)
    frontier = Frontier(r.crawl, admit=r.rules.check)
    for seed in r.crawl.seeds:
        await r.rules.load(seed)
        frontier.offer(seed, 0)
    if check is not None:
        await r.rules.load(url(check))
        frontier.offer(url(check), 1)
    report = await r.reader.run(frontier.offer)
    keys = [*report.counts, *frontier.refused]
    assert all(CANARY not in key for key in keys)
    assert CANARY not in repr(report)
    clean_logs(caplog)
    return frontier, report


def clean_logs(caplog: pytest.LogCaptureFixture) -> None:
    for record in caplog.records:
        assert CANARY not in record.getMessage()
        assert CANARY not in repr(vars(record).get("fields", ""))
        assert CANARY not in str(record.args)
        assert CANARY not in str(record.exc_info)
    assert CANARY not in caplog.text


async def test_canary_in_a_robots_comment(caplog: pytest.LogCaptureFixture) -> None:
    r = rig([robots(f"# {CANARY}\nUser-agent: * # {CANARY}\nDisallow: /x # {CANARY}\n")])
    await drive(r, caplog)


async def test_canary_in_a_rule(caplog: pytest.LogCaptureFixture) -> None:
    r = rig([robots(f"User-agent: *\nDisallow: /{CANARY}\nAllow: /{CANARY}/ok\n")])
    frontier, _ = await drive(r, caplog, check=f"{SITE}/{CANARY}/page")
    assert dict(frontier.refused) == {"robots_disallowed": 1}


async def test_canary_in_a_sitemap_line(caplog: pytest.LogCaptureFixture) -> None:
    lines = (
        f"Sitemap: https://elsewhere.test/{CANARY}.xml\n"
        f"Sitemap: {SITE}/{CANARY}.xml\nSitemap: {CANARY}\n"
    )
    r = rig([robots(lines), status(f"{SITE}/{CANARY}.xml", 404)])
    _, report = await drive(r, caplog)
    assert dict(report.counts) == {"sitemap_location_refused": 2, "sitemap_failed": 1}


async def test_canary_in_an_invalid_crawl_delay(caplog: pytest.LogCaptureFixture) -> None:
    r = rig([robots(f"User-agent: *\nCrawl-delay: {CANARY}\nDisallow: /y\n")])
    await drive(r, caplog)
    assert r.rules.crawl_delay("site.test") == 0.0


async def test_canary_in_a_sitemap_loc(caplog: pytest.LogCaptureFixture) -> None:
    r = rig(
        [
            status(f"{SITE}/robots.txt", 404),
            xml(f"{SITE}/s.xml", urlset(CANARY, f"{SITE}/{CANARY}", f"ftp://site.test/{CANARY}")),
        ],
        site={"sitemaps": [{"url": f"{SITE}/s.xml"}]},
    )
    frontier, report = await drive(r, caplog)
    assert dict(report.counts) == {"sitemap_url_invalid": 2}
    assert dict(frontier.refused) == {}


async def test_canary_in_an_unknown_sitemap_element_and_an_invalid_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unknown = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<{CANARY}>{CANARY}</{CANARY}><url><loc>{SITE}/a</loc><x>{CANARY}</x></url></urlset>"
    )
    r = rig(
        [
            status(f"{SITE}/robots.txt", 404),
            xml(f"{SITE}/s.xml", unknown),
            xml(f"{SITE}/t.xml", f"<{CANARY}>{CANARY}</{CANARY}>"),
            xml(f"{SITE}/u.xml", f"<!DOCTYPE {CANARY} [<!ENTITY a '{CANARY}'>]><urlset/>"),
        ],
        site={"sitemaps": [{"url": f"{SITE}/{n}.xml"} for n in "stu"]},
    )
    frontier, report = await drive(r, caplog)
    assert dict(report.counts) == {"sitemap_invalid": 2}
    assert frontier.pop() == (url(f"{SITE}/"), 0)
    assert frontier.pop() == (url(f"{SITE}/a"), 1)


async def test_canary_in_a_retry_after_value(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    exchanges = [status(f"{SITE}/a", 503, (("Retry-After", CANARY),), times=3)]
    r = rig(exchanges)
    response = await r.polite.get(url(f"{SITE}/a"))
    assert response.status == 503
    exchanges = [status(f"{SITE}/b", 429, (("Retry-After", f"{CANARY} 999"),), times=3)]
    r2 = rig([*exchanges, status(f"{SITE}/c", 503, (("Retry-After", "99999"), (CANARY, CANARY)))])
    await r2.polite.get(url(f"{SITE}/b"))
    with pytest.raises(HostUnavailable) as info:
        await r2.polite.get(url(f"{SITE}/c"))
    clean_error(info.value)
    clean_logs(caplog)


async def test_canary_in_the_body_of_a_500(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    r = rig(
        [
            status(f"{SITE}/robots.txt", 500, body=CANARY.encode(), times=3),
            status(f"{SITE}/s.xml", 500, body=CANARY.encode()),
        ],
        site={"sitemaps": [{"url": f"{SITE}/s.xml"}]},
    )
    frontier, report = await drive(r, caplog)
    assert frontier.pop() is None  # robots.txt unreachable: nothing is admitted
    assert dict(report.counts)["sitemap_location_refused"] == 1


async def test_canary_in_a_failing_sitemap_body(caplog: pytest.LogCaptureFixture) -> None:
    r = rig(
        [
            status(f"{SITE}/robots.txt", 404),
            status(f"{SITE}/s.xml", 500, body=CANARY.encode()),
            ok(f"{SITE}/t.xml", CANARY, "application/xml"),
        ],
        site={"sitemaps": [{"url": f"{SITE}/s.xml"}, {"url": f"{SITE}/t.xml"}]},
    )
    _, report = await drive(r, caplog)
    assert dict(report.counts) == {"sitemap_failed": 1, "sitemap_invalid": 1}


async def test_errors_raised_by_the_package_carry_no_value() -> None:
    errors: list[BaseException] = []
    r = rig([status(f"{SITE}/a", 429, (("Retry-After", "301"), ("X", CANARY)))])
    for path in ("a", "b"):
        with pytest.raises(HostUnavailable) as info:
            await r.polite.get(url(f"{SITE}/{path}"))
        errors.append(info.value)
    for bad in (CANARY, CANARY.encode()):
        with pytest.raises(connector_api.InvalidValue) as info2:
            r.rules.check(bad)  # type: ignore[arg-type]
        errors.append(info2.value)
    with pytest.raises(connector_api.InvalidValue) as info3:
        r.rules.check(url(f"{SITE}/{CANARY}"))
    errors.append(info3.value)
    with pytest.raises(connector_api.InvalidValue) as info4:
        Frontier(r.crawl, admit=lambda target: CANARY).offer(url(f"{SITE}/{CANARY}"), 0)
    errors.append(info4.value)
    for error in errors:
        clean_error(error)


def test_every_reason_code_passes_the_text_rule() -> None:
    codes = (
        *sitemaps.SITEMAP_REASONS,
        *frontier_calc.ADMIT_REASONS,
        polite_fetch.HostUnavailable.reason,
    )
    for code in codes:
        assert code.isascii()
        assert code == code.lower()
        assert len(code) <= 40
        assert connector_api.text_ok(code, connector_api.MAX_REASON_BYTES)
