"""The bound on the wildcard patterns of a robots.txt (criterion 3 of ``docs/work/M12-77.md``):
``SiteRules`` over the replay fetcher, and the connector. The engine: ``test_robots_bound_engine``.

Synthetic files only.
"""

from __future__ import annotations

import logging
import string
from collections.abc import Iterable

import pytest

from brain.connectors.web.identity_policy import item_path
from brain.connectors.web.page_policy import CrawlIncomplete
from brain.connectors.web.robots_policy import MAX_ROBOTS_BYTES
from brain.core import connector_api

from .crawl_support import SITE, Page, Web, drain, html, text, web
from .known_support import BOTH, OTHER
from .robots_reference import BOUND, best, filled
from .site_support import Rig, rig, robots, url

pytestmark = pytest.mark.anyio

WARNING = "web robots rules over the bound"
CLOSED = "robots_unreachable"
STAR = "User-agent: *"
PATHS = ("/", "/open/a", "/robots.txt", "/x1-aaaa", "/q?x=1")


def wild(count: int, tag: str = "w") -> list[str]:
    """Different patterns that have ``count`` characters together, each with a ``*`` inside."""
    found = filled(lambda n: f"/*{tag}{n:04d}" + "x" * 94, count)
    rest = count - sum(len(p) - 1 for p in found)
    short = filled(lambda n: f"/*{tag}{string.ascii_letters[n]}", rest)
    rest -= sum(len(p) - 1 for p in short)
    if rest:
        short[-1] += "y" * rest
    assert sum(len(p) - p.count("*") for p in {*found, *short}) == count
    return found + short


def lines(verb: str, patterns: Iterable[str]) -> list[str]:
    return [f"{verb}:{pattern}" for pattern in patterns]


def body(*given: str) -> bytes:
    made = "\n".join([*given, f"Sitemap: {SITE}/map.xml", ""]).encode()
    assert len(made) <= MAX_ROBOTS_BYTES
    return made


async def loaded(content: bytes) -> Rig:
    r = rig([robots(content)])
    await r.rules.load(url(f"{SITE}/"))
    return r


def code(number: int) -> str:
    """Three characters, another three for each number."""
    signs = string.ascii_letters + string.digits
    return signs[number // 62**2] + signs[number // 62 % 62] + signs[number % 62]


HALF = BOUND // 2
OPEN: dict[str, list[str]] = {
    "at the bound": [STAR, *lines("Disallow", wild(BOUND))],
    "one side each": [STAR, *lines("Allow", wild(HALF, "a")), *lines("Disallow", wild(HALF, "d"))],
    "both sides alike": [STAR, *lines("Allow", wild(HALF)), *lines("Disallow", wild(HALF))],
    "one rule 20,000 times": [STAR, *lines("Disallow", ["/*aaaabaaaa"] * 20_000)],
    "over for another crawler": [
        STAR,
        "Disallow: /x",
        "User-agent: other",
        *lines("Disallow", wild(BOUND + 1)),
    ],
    "over for all others": [
        "User-agent: brain",
        "Disallow: /x",
        STAR,
        *lines("Disallow", wild(BOUND + 1)),
    ],
    "20,000 prefixes": [STAR, *lines("Disallow", (f"/x{n:05d}" for n in range(20_000)))],
    "20,000 prefixes with a star": [STAR, *lines("Disallow", (f"/x{n}*" for n in range(20_000)))],
    "prefixes with a star and a dollar": [
        STAR,
        *lines("Disallow", (f"/x{n}*$" for n in range(20_000))),
    ],
    "whole addresses": [STAR, *lines("Disallow", (f"/x{n}$" for n in range(20_000)))],
    "many stars": [STAR, *lines("Disallow", ["/" + "*" * (2 * BOUND) + "x1"])],
}
SHUT: dict[str, list[str]] = {
    "one character more": [STAR, *lines("Disallow", wild(BOUND + 1))],
    "one character more to allow": [STAR, *lines("Allow", wild(BOUND + 1))],
    "over with both sides": [
        STAR,
        *lines("Allow", wild(HALF, "a")),
        *lines("Disallow", wild(HALF + 1, "d")),
    ],
    "over with the same rules on both sides": [
        STAR,
        *lines("Allow", wild(HALF + 1)),
        *lines("Disallow", wild(HALF + 1)),
    ],
    # ``é`` is one letter, and six characters in the normal form
    "over in the normal form alone": [STAR, *lines("Disallow", wild(BOUND - 7)), "Disallow: /*éz"],
    "over with a dollar": [STAR, *lines("Disallow", wild(BOUND - 2)), "Disallow: /*a$"],
    "20,000 rules": [  # with the ``Allow`` of the test
        STAR,
        *lines("Disallow", (f"/*aaaabaaaa{code(n)}" for n in range(19_999))),
    ],
    "over in two groups together": [
        "User-agent: brain",
        *lines("Disallow", wild(HALF, "a")),
        "User-agent: brain",
        *lines("Disallow", wild(HALF + 1, "b")),
    ],
}


def rules_in(given: list[str], verb: str) -> list[str]:
    """The patterns of the group for all crawlers, the only one of its file; each in normal form."""
    return [line.removeprefix(f"{verb}:") for line in given if line.startswith(f"{verb}:")]


@pytest.mark.parametrize("case", OPEN)
async def test_a_file_within_the_bound_answers_as_before(case: str) -> None:
    given = OPEN[case]
    r = await loaded(body(*given))
    for path in PATHS:
        if "over for" in case:
            allowed = path != "/x1-aaaa"
        else:
            allow, deny = (best(rules_in(given, verb), path) for verb in ("Allow", "Disallow"))
            allowed = allow >= deny or path == "/robots.txt"
        assert (r.rules.check(url(SITE + path)) is None) == allowed, path
    assert r.rules.sitemaps(url(f"{SITE}/")) == (f"{SITE}/map.xml",)


@pytest.mark.parametrize("case", SHUT)
async def test_a_file_past_the_bound_closes_its_origin(case: str) -> None:
    """As a file that cannot be used: also for what a rule allows and for ``/robots.txt``."""
    r = await loaded(body(*SHUT[case], "Allow: /open/", "Crawl-delay: 9"))
    assert [r.rules.check(url(SITE + path)) for path in PATHS] == [CLOSED] * len(PATHS)
    assert r.rules.sitemaps(url(f"{SITE}/")) == ()
    assert r.rules.crawl_delay("site.test") == 0


OVER = text(body(STAR, *lines("Disallow", wild(BOUND + 1))))
AT = text(body(STAR, *lines("Disallow", wild(BOUND))))


def two_hosts(first: Page, second: Page) -> Web:
    pages = {
        f"{SITE}/": html(f"{OTHER}/a", "/b", "/c", title="Home"),
        f"{SITE}/b": html(title="B"),
        f"{SITE}/c": html(title="C"),
        f"{SITE}/map.xml": Page(404),
        f"{SITE}/robots.txt": first,
        f"{OTHER}/a": html(title="A"),
        f"{OTHER}/robots.txt": second,
    }
    return web(pages, {"include": BOTH, "batch_pages": 1})


def warned(caplog: pytest.LogCaptureFixture, w: Web) -> list[int]:
    """The number in each warning since the last call; none holds an address."""
    counts = []
    for record in caplog.records:
        shown = str(record.__dict__)
        assert "site.test" not in shown
        assert "other.test" not in shown
        assert "/*w" not in shown
        if record.getMessage() == WARNING:
            fields = record.__dict__["fields"]
            assert record.levelno == logging.WARNING
            assert fields == {"source_id": str(w.source.id), "count": fields["count"]}
            counts.append(fields["count"])
    caplog.clear()
    return counts


HOSTS = {"none": (AT, AT, []), "one": (AT, OVER, [1]), "both": (OVER, OVER, [2])}


@pytest.mark.parametrize("case", HOSTS)
async def test_one_warning_for_each_pass(case: str, caplog: pytest.LogCaptureFixture) -> None:
    """``both``: the second host is met as a second seed."""
    caplog.set_level(logging.DEBUG)
    first, second, counts = HOSTS[case]
    w = two_hosts(first, second)
    if case == "both":
        seeds = [{"url": f"{SITE}/"}, {"url": f"{OTHER}/a"}]
        w = web(w.transport.pages, {"include": BOTH, "batch_pages": 1, "seeds": seeds})
    connector = w.connector()
    batches, checkpoint = await drain(connector, w.source)
    assert len(batches) > 1 or case == "both"
    assert warned(caplog, w) == counts
    await drain(connector, w.source, checkpoint.value)
    assert warned(caplog, w) == counts
    if counts:
        with pytest.raises(CrawlIncomplete):
            await connector.discover(w.source)
    else:
        await connector.discover(w.source)
    assert warned(caplog, w) == counts


async def test_a_host_that_only_a_known_page_stands_on_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The robots.txt is read after the pass; the page is kept, without evidence."""
    pages = {f"{SITE}/": html("/cut"), f"{OTHER}/robots.txt": OVER}
    w = web(pages, {"include": BOTH, "max_depth": 0})
    w.view.add(f"{OTHER}/a")
    connector = w.connector()
    found = await connector.discover(w.source)
    kept = {i.ref.external_id: (i.status, i.reason) for i in found.items}
    assert kept[f"{OTHER}/a"] == ("skipped", "fetch_failed")
    assert warned(caplog, w) == [1]


async def test_a_page_past_the_bound_has_no_evidence() -> None:
    w = web({f"{SITE}/": html(), f"{SITE}/robots.txt": OVER})
    ref = connector_api.ItemRef(f"{SITE}/", item_path(url(f"{SITE}/")), None)
    with pytest.raises(connector_api.PermissionUnknown):
        await w.connector().permissions(w.source, ref)
    assert f"{SITE}/" not in w.asked()
