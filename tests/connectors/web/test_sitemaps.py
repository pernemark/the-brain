"""Criterion 7: reading sitemaps into a real frontier, on the replay fetcher."""

import gzip

import pytest

from brain.connectors.web.frontier_calc import Frontier
from brain.connectors.web.sitemaps import SITEMAP_DEPTH, SITEMAP_REASONS, SitemapReport
from brain.core import connector_api
from brain.testing.fake_fetch import Exchange

from .site_support import SITE, Rig, index, ok, rig, robots, status, urlset, xml

pytestmark = pytest.mark.anyio


def no_robots() -> Exchange:
    return status(f"{SITE}/robots.txt", 404)


async def run(r: Rig) -> tuple[SitemapReport, list[str], Frontier]:
    frontier = Frontier(r.crawl, admit=r.rules.check)
    for seed in r.crawl.seeds:
        await r.rules.load(seed)
        frontier.offer(seed, 0)
    report = await r.reader.run(frontier.offer)
    admitted: list[str] = []
    while (item := frontier.pop()) is not None:
        admitted.append(item[0].text)
    return report, admitted, frontier


def pages(*names: str) -> str:
    return urlset(*[f"{SITE}/{name}" for name in names])


def configured(*locations: str) -> dict[str, object]:
    return {"sitemaps": [{"url": location} for location in locations]}


async def test_a_configured_sitemap_is_read() -> None:
    r = rig(
        [no_robots(), xml(f"{SITE}/sitemap.xml", pages("a", "b"))],
        site=configured(f"{SITE}/sitemap.xml"),
    )
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/a", f"{SITE}/b"]
    assert report == SitemapReport(report.counts, True)
    assert dict(report.counts) == {}


async def test_a_sitemap_line_of_robots_txt_is_read() -> None:
    r = rig(
        [
            robots(f"Sitemap: {SITE}/map.xml\nUser-agent: *\nDisallow: /nothing\n"),
            xml(f"{SITE}/map.xml", pages("a")),
        ]
    )
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/a"]
    assert report.complete


async def test_robots_sitemaps_can_be_switched_off() -> None:
    r = rig([robots(f"Sitemap: {SITE}/map.xml\n")], site={"use_robots_sitemaps": False})
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/"]
    assert r.asked() == [f"{SITE}/robots.txt"]
    assert report.complete


async def test_locations_come_configured_first_then_robots_without_duplicates() -> None:
    r = rig(
        [
            robots(
                f"Sitemap: {SITE}/two.xml\nSitemap: {SITE}/one.xml\nSitemap: {SITE}/two.xml#x\n"
            ),
            xml(f"{SITE}/one.xml", pages("1")),
            xml(f"{SITE}/two.xml", pages("2")),
            xml(f"{SITE}/three.xml", pages("3")),
        ],
        site=configured(f"{SITE}/one.xml", f"{SITE}/three.xml"),
    )
    _, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/1", f"{SITE}/3", f"{SITE}/2"]


async def test_an_index_with_two_sitemaps_one_gzipped() -> None:
    packed = Exchange(
        "GET",
        f"{SITE}/s2.xml.gz",
        200,
        (("Content-Type", "application/gzip"),),
        gzip.compress(pages("z").encode()),
    )
    r = rig(
        [
            no_robots(),
            xml(f"{SITE}/index.xml", index(f"{SITE}/s1.xml", f"{SITE}/s2.xml.gz")),
            xml(f"{SITE}/s1.xml", pages("y")),
            packed,
        ],
        site=configured(f"{SITE}/index.xml"),
    )
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/y", f"{SITE}/z"]
    assert report.complete
    assert r.asked()[-3:] == [f"{SITE}/index.xml", f"{SITE}/s1.xml", f"{SITE}/s2.xml.gz"]


async def test_a_nested_index_is_counted_and_not_read() -> None:
    r = rig(
        [
            no_robots(),
            xml(f"{SITE}/index.xml", index(f"{SITE}/inner.xml")),
            xml(f"{SITE}/inner.xml", index(f"{SITE}/deep.xml")),
            xml(f"{SITE}/deep.xml", pages("never")),
        ],
        site=configured(f"{SITE}/index.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_nested": 1}
    assert not report.complete  # not to read it is our limit: its pages are not seen (M12-53)
    assert admitted == [f"{SITE}/"]
    assert f"{SITE}/deep.xml" not in r.asked()


async def test_a_sitemap_on_another_host_is_refused_and_never_fetched() -> None:
    r = rig(
        [
            robots(
                "Sitemap: https://elsewhere.test/s.xml\nSitemap: http://169.254.169.254/s.xml\n"
            ),
            xml(f"{SITE}/index.xml", index("https://elsewhere.test/s2.xml", "ftp://site.test/x")),
            ok("https://elsewhere.test/s.xml", pages("x")),
        ],
        site=configured(f"{SITE}/index.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_location_refused": 4}
    assert all("elsewhere" not in asked and "169.254" not in asked for asked in r.asked())
    assert admitted == [f"{SITE}/"]


async def test_a_sitemap_disallowed_by_robots_is_refused_and_never_fetched() -> None:
    r = rig(
        [
            robots(f"User-agent: *\nDisallow: /hidden/\nSitemap: {SITE}/hidden/s.xml\n"),
            xml(f"{SITE}/hidden/s.xml", pages("x")),
            xml(f"{SITE}/index.xml", index(f"{SITE}/hidden/s2.xml")),
        ],
        site=configured(f"{SITE}/index.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_location_refused": 2}
    assert f"{SITE}/hidden/s.xml" not in r.asked()
    assert admitted == [f"{SITE}/"]


async def test_a_sitemap_outside_scope_exclusion_is_refused() -> None:
    r = rig(
        [robots(f"Sitemap: {SITE}/private/s.xml\n")],
        crawl={"exclude": [{"path_prefix": "/private/"}]},
    )
    report, _, _ = await run(r)
    assert dict(report.counts) == {"sitemap_location_refused": 1}
    assert r.asked() == [f"{SITE}/robots.txt"]


async def test_excluded_addresses_on_another_port_are_never_asked_for() -> None:
    """Criterion 6 of M12-47: robots.txt and a sitemap name excluded addresses on port 8088."""
    base = "http://site.test:8088"
    r = rig(
        [
            robots(f"Sitemap: {base}/private/s.xml\nSitemap: {base}/map.xml\n", base),
            xml(f"{base}/map.xml", urlset(f"{base}/private/p", f"{base}/a")),
            xml(f"{base}/index.xml", index(f"{base}/private/s2.xml")),
        ],
        crawl={
            "seeds": [{"url": f"{base}/"}],
            "include": [{"host": "site.test", "port": 8088}],
            "exclude": [{"path_prefix": "/private/"}],
        },
        site=configured(f"{base}/index.xml"),
        ports=(8088,),
    )
    report, admitted, frontier = await run(r)
    assert admitted == [f"{base}/", f"{base}/a"]
    assert frontier.refused["excluded"] == 1
    assert dict(report.counts) == {"sitemap_location_refused": 2}
    assert sorted(r.asked()) == [f"{base}/index.xml", f"{base}/map.xml", f"{base}/robots.txt"]


async def test_a_sitemap_on_an_origin_outside_the_path_prefix_of_scope_is_read() -> None:
    r = rig(
        [no_robots(), xml(f"{SITE}/sitemap.xml", pages("docs/a", "other/b"))],
        crawl={
            "seeds": [{"url": f"{SITE}/docs/"}],
            "include": [{"host": "site.test", "path_prefix": "/docs/"}],
        },
        site=configured(f"{SITE}/sitemap.xml"),
    )
    report, admitted, frontier = await run(r)
    assert admitted == [f"{SITE}/docs/", f"{SITE}/docs/a"]
    assert frontier.refused["out_of_scope"] == 1  # counted by the frontier, not by the reader
    assert dict(report.counts) == {}


async def test_a_404_and_a_500_sitemap_are_failed() -> None:
    r = rig(
        [
            no_robots(),
            status(f"{SITE}/a.xml", 404),
            status(f"{SITE}/b.xml", 500),
            xml(f"{SITE}/c.xml", pages("c")),
        ],
        site=configured(f"{SITE}/a.xml", f"{SITE}/b.xml", f"{SITE}/c.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_failed": 2}
    assert report.complete is False
    assert admitted == [f"{SITE}/", f"{SITE}/c"]


async def test_a_fetch_error_and_a_host_given_up_are_failed() -> None:
    r = rig(
        [
            no_robots(),
            status(f"{SITE}/a.xml", 503, (("Retry-After", "999"),)),
            xml(f"{SITE}/b.xml", pages("b")),
        ],
        site=configured(f"{SITE}/a.xml", f"{SITE}/b.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_failed": 2}
    assert not report.complete
    assert admitted == [f"{SITE}/"]


async def test_a_sitemap_too_large_for_the_fetch_limit_is_counted() -> None:
    r = rig(
        [no_robots(), xml(f"{SITE}/a.xml", pages(*[f"p{n}" for n in range(50)]))],
        site=configured(f"{SITE}/a.xml"),
    )
    from dataclasses import replace

    r.reader._source = replace(
        r.reader._source, limits=connector_api.SourceLimits(max_item_bytes=100)
    )
    report, _, _ = await run(r)
    assert dict(report.counts) == {"sitemap_too_large": 1}
    assert not report.complete


async def test_an_invalid_document_is_counted() -> None:
    r = rig([no_robots(), xml(f"{SITE}/a.xml", "<html/>")], site=configured(f"{SITE}/a.xml"))
    report, _, _ = await run(r)
    assert dict(report.counts) == {"sitemap_invalid": 1}
    assert not report.complete


async def test_a_gzip_bomb_is_counted_as_too_large() -> None:
    import zlib

    packer = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    bomb = b"".join(packer.compress(b"\x00" * 1_048_576) for _ in range(60)) + packer.flush()
    r = rig(
        [
            no_robots(),
            Exchange("GET", f"{SITE}/b.xml.gz", 200, (("Content-Type", "application/gzip"),), bomb),
        ],
        site=configured(f"{SITE}/b.xml.gz"),
    )
    report, _, _ = await run(r)
    assert dict(report.counts) == {"sitemap_too_large": 1}


async def test_a_text_sitemap_and_invalid_entries() -> None:
    body = f"{SITE}/t1\nnot a url\n{SITE}/t2\nftp://site.test/x\n"
    r = rig(
        [no_robots(), ok(f"{SITE}/s.txt", body, "text/plain")], site=configured(f"{SITE}/s.txt")
    )
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/t1", f"{SITE}/t2"]
    assert dict(report.counts) == {"sitemap_url_invalid": 2}
    assert report.complete


async def test_a_redirect_of_a_sitemap_out_of_scope_is_refused() -> None:
    r = rig(
        [
            no_robots(),
            status(f"{SITE}/s.xml", 301, (("Location", "https://elsewhere.test/s.xml"),)),
            xml("https://elsewhere.test/s.xml", pages("x")),
        ],
        site=configured(f"{SITE}/s.xml"),
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_failed": 1}
    assert admitted == [f"{SITE}/"]


async def test_a_redirect_within_scope_is_followed() -> None:
    r = rig(
        [
            no_robots(),
            status(f"{SITE}/s.xml", 301, (("Location", f"{SITE}/real.xml"),)),
            xml(f"{SITE}/real.xml", pages("a")),
        ],
        site=configured(f"{SITE}/s.xml"),
    )
    _, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/a"]


async def test_max_sitemaps_at_and_past_its_bound() -> None:
    maps = [xml(f"{SITE}/m{n}.xml", pages(f"p{n}")) for n in range(3)]
    for bound, fetched, limit in ((3, 3, 0), (2, 2, 1), (0, 0, 3)):
        r = rig(
            [no_robots(), *[Exchange(**{**vars(m), "used": 0}) for m in maps]],
            site={**configured(*[f"{SITE}/m{n}.xml" for n in range(3)]), "max_sitemaps": bound},
        )
        report, admitted, _ = await run(r)
        assert len(r.asked()) - 1 == fetched, bound
        assert dict(report.counts).get("sitemap_limit", 0) == limit
        assert report.complete is (limit == 0)
        assert len(admitted) == 1 + fetched


async def test_max_sitemaps_counts_index_files_and_limits_index_entries() -> None:
    r = rig(
        [
            no_robots(),
            xml(f"{SITE}/index.xml", index(*[f"{SITE}/m{n}.xml" for n in range(5)])),
            *[xml(f"{SITE}/m{n}.xml", pages(f"p{n}")) for n in range(5)],
        ],
        site={**configured(f"{SITE}/index.xml"), "max_sitemaps": 3},
    )
    report, admitted, _ = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/p0", f"{SITE}/p1"]
    assert dict(report.counts) == {"sitemap_limit": 3}
    assert not report.complete


async def test_duplicates_of_a_seed_and_of_each_other_are_seen() -> None:
    r = rig(
        [
            no_robots(),
            xml(
                f"{SITE}/s.xml",
                urlset(f"{SITE}/", f"{SITE}/a", f"{SITE}/a#frag", "https://elsewhere.test/x"),
            ),
        ],
        site=configured(f"{SITE}/s.xml"),
    )
    report, admitted, frontier = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/a"]
    assert dict(frontier.refused) == {"seen": 2, "out_of_scope": 1}
    assert dict(report.counts) == {}
    assert report.complete


async def test_urls_are_offered_at_depth_one() -> None:
    assert SITEMAP_DEPTH == 1
    r = rig(
        [no_robots(), xml(f"{SITE}/s.xml", pages("a"))],
        site=configured(f"{SITE}/s.xml"),
        crawl={"max_depth": 0},
    )
    report, admitted, frontier = await run(r)
    assert admitted == [f"{SITE}/"]
    assert dict(frontier.refused) == {"too_deep": 1}
    seen: list[int] = []
    r2 = rig([no_robots(), xml(f"{SITE}/s.xml", pages("a"))], site=configured(f"{SITE}/s.xml"))

    def spy(target: object, depth: int) -> str | None:
        seen.append(depth)
        return None

    await r2.reader.run(spy)
    assert seen == [1]
    assert report.complete


async def test_page_limit_in_the_middle_of_a_document_stops_the_reader() -> None:
    r = rig(
        [
            no_robots(),
            xml(f"{SITE}/s1.xml", pages("a", "b", "c", "d")),
            xml(f"{SITE}/s2.xml", pages("e")),
        ],
        site=configured(f"{SITE}/s1.xml", f"{SITE}/s2.xml"),
        crawl={"max_pages": 3},
    )
    report, admitted, frontier = await run(r)
    assert admitted == [f"{SITE}/", f"{SITE}/a", f"{SITE}/b"]
    assert frontier.refused["page_limit"] == 1  # "c" stopped the reader; "d" was never offered
    assert f"{SITE}/s2.xml" not in r.asked()
    assert report.complete is False


async def test_truncated_sitemaps_make_the_report_incomplete() -> None:
    r = rig(
        [
            no_robots(),
            ok(f"{SITE}/s.txt", "\n".join(f"{SITE}/p{n}" for n in range(50_001)), "text/plain"),
        ],
        site=configured(f"{SITE}/s.txt"),
        crawl={"max_pages": 100_000, "max_query_variants": 10},
    )
    report, admitted, _ = await run(r)
    assert dict(report.counts) == {"sitemap_truncated": 1}
    assert not report.complete
    assert len(admitted) == 50_001


async def test_the_same_admitted_urls_in_the_same_order_on_every_pass() -> None:
    def fixtures() -> list[Exchange]:
        return [
            robots(f"Sitemap: {SITE}/index.xml\nUser-agent: *\nDisallow: /nope\n"),
            xml(f"{SITE}/index.xml", index(f"{SITE}/s1.xml", f"{SITE}/s2.xml")),
            xml(f"{SITE}/s1.xml", pages("a", "nope", "b")),
            xml(f"{SITE}/s2.xml", pages("c", "a")),
        ]

    results = [await run(rig(fixtures())) for _ in range(2)]
    assert results[0][1] == results[1][1] == [f"{SITE}/", f"{SITE}/a", f"{SITE}/b", f"{SITE}/c"]
    assert dict(results[0][0].counts) == dict(results[1][0].counts)
    assert dict(results[0][2].refused) == {"robots_disallowed": 1, "seen": 1}


def test_reasons_pass_the_text_rule() -> None:
    assert len(SITEMAP_REASONS) == 8
    assert len(set(SITEMAP_REASONS)) == 8
    for code in SITEMAP_REASONS:
        assert code.isascii()
        assert code == code.lower()
        assert len(code) <= 40
        assert connector_api.text_ok(code, connector_api.MAX_REASON_BYTES)


def test_the_report_is_an_exact_value() -> None:
    with pytest.raises(connector_api.InvalidValue):
        SitemapReport({}, True)
