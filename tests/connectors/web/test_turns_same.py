"""A turn for the event loop changes nothing else (criteria 6 to 8 of ``docs/work/M12-77.md``).

The clock of the turns is the test's own: it stands still (no turn), or every reading of it is a
second later (a turn before every entry). Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

import pytest

from brain.connectors.web import budget_calc, html_policy, polite_fetch, site_rules, url_policy
from brain.connectors.web.page_policy import PageOutcome
from brain.connectors.web.site_rules import SiteRules
from brain.connectors.web.url_policy import WebUrl
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import Replayed

from .crawl_support import (
    SITE,
    Page,
    SiteTransport,
    Web,
    drain,
    html,
    redirect,
    status,
    text,
    web,
)
from .known_support import BOTH, OTHER, sitemap, sitemap_index
from .turns_support import (
    AWAY,
    ENTRIES,
    NORMALISE,
    PLACES,
    Loop,
    begin,
    costly,
    crawl,
    discover,
)

pytestmark = pytest.mark.anyio

# --- a turn before every entry, and none (criterion 6) ---


class OneAtATime(SiteTransport):
    """Every request gives the loop its rounds, and two at once are an error."""

    busy = False

    async def send(self, hop: Hop) -> Replayed:
        assert not self.busy
        self.busy = True
        try:
            for _ in range(3):
                await asyncio.sleep(0)
            return await super().send(hop)
        finally:
            self.busy = False


def whole_site(config: dict[str, Any]) -> Web:
    """Seeds on two hosts, a sitemap index, links, redirects, duplicates and refused addresses."""
    links = ["/a", "/b", "/a", "/moved", "/away", "/copy", "/shut/x", "mailto:x", f"{AWAY}/x"]
    links += ["/q?v=1", "/q?v=2", "/q?v=3", "/gone", "/x/x/x/x", f"{OTHER}/o", "/last"]
    maps = ["/one.xml", "/one.xml", "/shut/two.xml", "/three.xml", "/four.xml"]
    robots = f"User-agent: *\nDisallow: /shut/\nDisallow: /*secret\nSitemap: {SITE}/index.xml\n"
    pages = {
        "/": html(*links, title="Home"),
        "/a": html("/a1", "/b", title="A"),
        "/a1": html("/a2", title="A1"),
        "/a2": html(title="A2"),
        "/b": html("/a", title="B"),
        "/moved": redirect("/target"),
        "/target": html(title="Target"),
        "/away": redirect("https://third.test/x"),
        "/copy": html(title="A2"),
        **{f"/q?v={n}": html(title=f"Q{n}") for n in range(1, 4)},
        "/gone": status(404),
        "/last": html(title="Last"),
        "/robots.txt": text(robots),
        "/index.xml": sitemap_index(*maps),
        "/one.xml": sitemap("/s1", "/a", "/s-secret", "/s2"),
        "/three.xml": sitemap("/s3"),
        "/four.xml": sitemap("/s4"),
        **{f"/s{n}": html(title=f"S{n}") for n in range(1, 5)},
        "/k1": html(title="K1"),
        "/k2": status(404),
        "/shut/k": html(title="K"),
    }
    served = {SITE + path: page for path, page in pages.items()}
    served |= {"https://third.test/x": html(title="X"), f"{OTHER}/": html("/o", title="Other")}
    served |= {f"{OTHER}/o": html(title="O"), f"{OTHER}/robots.txt": text("Sitemap: /none.xml")}
    seeds = [{"url": address} for address in (f"{SITE}/", f"{SITE}/a", f"{OTHER}/")]
    base = {"seeds": seeds, "include": BOTH, "batch_pages": 3}
    w = web(served, base | config, transport_type=OneAtATime)
    w.view.add(*(SITE + path for path in ("/k1", "/k2", "/shut/k", "/a2", "/s3")))
    return w


LIMITS: dict[str, tuple[dict[str, Any], tuple[object, str, int] | None, str | None]] = {
    "none": ({}, None, None),
    "max_pages": ({"max_pages": 7}, None, "page_limit"),
    "max_depth": ({"max_depth": 0}, None, "too_deep"),
    "max_sitemaps": ({"max_sitemaps": 2}, None, "sitemap_limit"),
    "max_query_variants": ({"max_query_variants": 1}, None, "query_variants"),
    "MAX_ORIGINS": ({}, (site_rules, "MAX_ORIGINS", 1), "origin_limit"),
    "CRAWL_URL_BYTES": ({}, (budget_calc, "CRAWL_URL_BYTES", 20_000), "url_budget"),
    "MAX_LINKS_PER_PAGE": ({}, (html_policy, "MAX_LINKS_PER_PAGE", 3), "links_truncated"),
}


def shown(outcome: PageOutcome) -> tuple[object, ...]:
    return tuple(getattr(outcome, field.name) for field in dataclasses.fields(outcome))


async def everything(limit: str, caplog: pytest.LogCaptureFixture) -> dict[str, object]:
    """What a pass, two passes of ``changes`` and a ``discover`` give, and what they ask for."""
    config = LIMITS[limit][0]
    caplog.clear()
    w = whole_site(config)
    one = w.crawl()
    await one.start()
    outcomes = []
    while (outcome := await one.step()) is not None:
        outcomes.append(shown(outcome))
    found: dict[str, object] = {
        "outcomes": outcomes,
        "report": one.report(),
        "uncrawled": one.uncrawled(),
        "budget": vars(one._budget),
        "asked": w.asked(),
    }
    w = whole_site(config)
    connector = w.connector()
    batches, checkpoint = await drain(connector, w.source)
    more, last = await drain(connector, w.source, checkpoint.value)
    found |= {"batches": (batches, more), "checkpoints": (checkpoint, last), "asked 2": w.asked()}
    w = whole_site(config)
    listing = await discover(w)
    found |= {"items": listing.items, "collections": listing.collections}
    found |= {"partial": listing.partial, "asked 3": w.asked()}
    found["log"] = [
        (r.getMessage(), r.__dict__.get("fields", {}).get("count")) for r in caplog.records
    ]
    return found


@pytest.mark.parametrize("limit", LIMITS)
async def test_turns_change_nothing(
    limit: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    _, lowered, reason = LIMITS[limit]
    if lowered is not None:
        monkeypatch.setattr(*lowered)
    with monkeypatch.context() as patch:
        still = Loop(patch)
        without = await everything(limit, caplog)
        assert still.turns == 0
    with monkeypatch.context() as patch:
        always = Loop(patch, each_reading=1)
        with_turns = await everything(limit, caplog)
        assert always.turns > 100
    for name, value in without.items():
        assert with_turns[name] == value, name
    report = without["report"]
    counts = report.counts  # type: ignore[attr-defined]
    usual = {"robots_disallowed", "link_invalid", "duplicate_content", "redirect_out_of_scope"}
    usual |= {"gone", "seen", "out_of_scope", "trap_repeat", "sitemap_location_refused"}
    assert set(counts) >= (usual if reason is None else {reason})


# --- cancelled in a turn (criterion 7) ---


def locked(w: Web) -> list[str]:
    """The hosts whose turn somebody holds."""
    return [host for (_, host), turn in polite_fetch._TURNS.items() if turn.lock.locked()]


async def cancelled_in_a_turn(
    run: Any, calls: list[int], loop: Loop, after: int = ENTRIES // 2
) -> None:
    """``run`` cancelled while it waits in the first turn after ``after`` calls: no other entry is
    taken, and no task is left."""
    before = asyncio.all_tasks()
    task = asyncio.ensure_future(run)

    def cancel() -> None:
        if len(calls) >= after and not task.cancelling():
            calls_then.append(len(calls))
            task.cancel()

    calls_then: list[int] = []
    loop.in_turn = cancel
    with pytest.raises(asyncio.CancelledError):
        await task
    loop.in_turn = lambda: None
    assert calls_then == [len(calls)]
    assert asyncio.all_tasks() == before


@pytest.mark.parametrize("name", PLACES)
async def test_cancelled_in_a_turn(
    name: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No entry after it, no task, no host's turn held, nothing logged; and it runs again."""
    caplog.set_level(logging.INFO)
    place = PLACES[name]
    w = place.site()
    calls = costly(monkeypatch, place.entry, lambda: None)
    loop = Loop(monkeypatch, each_reading=1)
    await cancelled_in_a_turn(place.run(w), calls, loop)
    assert ENTRIES // 2 <= len(calls) < ENTRIES * 2
    assert locked(w) == []
    assert not caplog.records
    asked = w.asked()
    await asyncio.sleep(0)
    assert w.asked() == asked
    await place.run(w)


async def test_changes_after_a_cancelled_one_begins_a_new_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The links of ``/a`` are half offered: that pass does not go on."""
    pages = {f"{SITE}/": html("/a", title="Home")}
    pages[f"{SITE}/a"] = html(*(f"/l{n}" for n in range(ENTRIES)), title="A")
    pages |= {f"{SITE}/l{n}": html(title=f"L{n}") for n in range(ENTRIES)}
    config = {"batch_pages": 40}
    undisturbed, w = web(pages, config), web(pages, config)
    connector = w.connector()
    calls = costly(monkeypatch, NORMALISE, lambda: None)
    loop = Loop(monkeypatch, each_reading=1)
    await cancelled_in_a_turn(connector.changes(w.source, None), calls, loop, after=20)
    assert w.asked() == [f"{SITE}/robots.txt", f"{SITE}/", f"{SITE}/a"]
    w.reset_requests()
    batches, checkpoint = await drain(connector, w.source)
    expected, expected_checkpoint = await drain(undisturbed.connector(), undisturbed.source)
    assert (batches, checkpoint) == (expected, expected_checkpoint)
    assert w.asked() == undisturbed.asked()
    assert sum(len(batch.changes) for batch in batches) == ENTRIES + 2


async def test_a_turn_comes_before_anything_of_the_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whenever the pass waits in a turn, it holds the charge of the addresses it admitted and no
    other, and the rules of no address were loaded without being asked."""
    loop = Loop(monkeypatch, each_reading=1)
    w = whole_site({})
    one = w.crawl()
    loads = costly(monkeypatch, (SiteRules, "load"), lambda: None)
    checks = costly(monkeypatch, (SiteRules, "check"), lambda: None)
    waits = []

    def look() -> None:
        frontier = one._frontier
        if frontier is None:  # the pass counts what the source holds: it has no address yet
            assert one._budget.crawl == len(loads) == 0
            return
        held = [*frontier._admitted, *frontier._aliases]
        charged = sum(budget_calc.charge(address(text)) for text in held)
        buffered = one._budget.crawl - charged  # by the sitemaps, until their entries are offered
        waits.append((len(loads) - len(checks), buffered))

    loop.in_turn = look
    await one.start()
    started = len(waits)
    while await one.step() is not None:
        pass
    assert started > 20
    assert len(waits) > started + 20
    assert {buffered for _, buffered in waits[started:]} == {0}
    # one load for each seed has no check: that for the ``Sitemap`` lines
    unasked = [missing for missing, _ in waits]
    assert set(unasked[started:]) == {unasked[-1]}


@pytest.mark.parametrize("name", PLACES)
async def test_no_turn_between_the_rules_and_the_question(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SiteRules.load`` and the ``check`` of the same address follow each other: rules that end
    in a turn between them would not be read again."""
    loop = Loop(monkeypatch, each_reading=1)
    place = PLACES[name]
    w = place.site()
    seen: list[str] = []
    costly(monkeypatch, (SiteRules, "load"), lambda: seen.append("load"))
    costly(monkeypatch, (SiteRules, "check"), lambda: seen.append("check"))
    loop.in_turn = lambda: seen.append("turn")
    await place.run(w)
    assert seen.count("turn") >= ENTRIES
    assert ("load", "turn", "check") not in zip(seen, seen[1:], seen[2:], strict=False)


def address(raw: str) -> WebUrl:
    found = url_policy.normalise(raw)
    assert isinstance(found, WebUrl)
    return found


# --- by time (criterion 8) ---


async def test_an_ordinary_site_makes_no_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock of the turns stands still, and the waits of the pass do not move it."""
    loop = Loop(monkeypatch)
    w = whole_site({"min_delay_seconds": 1})
    await drain(w.connector(), w.source)
    assert w.clock.now > 1010
    await discover(w)
    assert loop.turns == 0


@pytest.mark.parametrize("run", [begin, crawl])
async def test_about_fifty_entries_of_a_millisecond_between_two_turns(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn itself takes 60 ms here, which are no work of the connector."""
    lines = "".join(f"Sitemap: {AWAY}/{n}\n" for n in range(90))
    links = html(*(f"{AWAY}/{n}" for n in range(400)))
    w = web({f"{SITE}/": links, f"{SITE}/robots.txt": text(lines)})
    loop = Loop(monkeypatch, each_turn=0.06)
    calls = costly(monkeypatch, NORMALISE, lambda: loop.add(0.001))
    at: list[int] = []
    loop.in_turn = lambda: at.append(len(calls))
    await run(w)
    assert len(at) == len(calls) // 50 >= 1
    assert all(48 <= later - earlier <= 52 for earlier, later in zip([0, *at], at, strict=False))


async def test_the_clock_of_the_pass_is_not_that_of_the_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A test, or a caller, places the pass's own clock, and it can stand still."""
    w = web({f"{SITE}/": html(*(f"{AWAY}/{n}" for n in range(ENTRIES)))})
    loop = Loop(monkeypatch, each_reading=1)
    await crawl(w)
    assert w.clock.now == 1000.0
    assert loop.turns >= ENTRIES


# --- the lines of an origin, once ---


async def test_the_sitemap_lines_of_an_origin_are_taken_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not once for each of its seeds; the lines past the bound are counted once too."""
    sites = {SITE: 101, OTHER: 3}
    pages: dict[str, Page] = {}
    for host, count in sites.items():
        lines = "".join(f"Sitemap: {AWAY}/{host[8]}{n}\n" for n in range(count))
        pages[f"{host}/robots.txt"] = text(f"User-agent: *\nDisallow: /\n{lines}")
    seeds = [{"url": f"{host}/{n}"} for n in range(30) for host in sites]
    w = web(pages, {"include": BOTH, "seeds": seeds})
    calls = costly(monkeypatch, NORMALISE, lambda: None)
    one = w.crawl()
    before = len(calls)
    await one.start()
    assert len(calls) - before == 103
    counts = one.report().counts
    assert (counts["sitemap_location_refused"], counts["sitemap_limit"]) == (103, 1)


async def test_two_origins_of_one_host_have_lines_of_their_own() -> None:
    """The scheme and the port are part of an origin (``http`` on 443 differs in the scheme alone).
    Lines that were passed over in silence would leave the pass complete, and a reconcile would then
    delete the pages that only that sitemap lists."""
    origins = [SITE, f"{SITE}:8443", "http://site.test:443"]
    pages: dict[str, Page] = {}
    for number, origin in enumerate(origins):
        pages[f"{origin}/"] = html(title=f"Home {number}")
        pages[f"{origin}/robots.txt"] = text(f"Sitemap: {origin}/map{number}.xml\n")
        pages[f"{origin}/map{number}.xml"] = text(
            f"<urlset><url><loc>{origin}/only{number}</loc></url></urlset>",
            content_type="application/xml",
        )
        pages[f"{origin}/only{number}"] = html(title=f"Only {number}")
    include = [
        {"scheme": scheme, "host": "site.test", "port": port}
        for scheme, port in (("https", 443), ("https", 8443), ("http", 443))
    ]
    seeds = [{"url": f"{origin}/"} for origin in origins]
    w = web(pages, {"include": include, "seeds": seeds}, fetch_ports=[443, 8443])
    listed = {item.ref.external_id for item in (await discover(w)).items}
    assert {f"{origin}/only{number}" for number, origin in enumerate(origins)} <= listed
