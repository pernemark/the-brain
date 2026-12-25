"""M12-48: a page that now redirects to an address that the fetch layer refuses, or to a page over
the item limit.

The page itself answered with a redirect, so it no longer gives its content to anybody, and it goes
with the pass that sees it. A page whose own address is refused was not asked: it keeps what is
known of it. The refused addresses are private ones, ports that are not allowed and the like; none
is ever sent a request. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import dataclasses
import itertools
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import pytest

from brain.connectors.web import page_policy, polite_fetch, politeness_calc
from brain.connectors.web.page_policy import CrawlIncomplete, PageOutcome, PageUnavailable
from brain.connectors.web.polite_fetch import PoliteFetcher
from brain.connectors.web.url_policy import WebUrl
from brain.core import connector_api
from brain.core.connector_errors import REFUSED_REASONS
from brain.core.fetch_adapters import Hop
from brain.testing.fake_fetch import FAKE_PUBLIC_ADDRESS, FakeResolver, Replayed

from .crawl_support import SITE, Page, Web, drain, html, redirect, status, text, web
from .full_support import by_changes, by_discover, cost, full
from .known_support import BOTH, OTHER, ChangingTransport, Engine, Start, addressed, changing

pytestmark = pytest.mark.anyio

LIMIT = 4000  # the item limit of these sources
BIG = text("x" * (LIMIT + 1))
PRIVATE = "10.0.0.5"
INSIDE = "https://inside.test/x"  # resolves to PRIVATE, and no rule includes it
CANARY = "LEAK-CANARY-TARGET"
PAGE = f"{SITE}/p"


@dataclass
class Answering(ChangingTransport):
    """``later`` maps an address to what it answers from its second request on: a page, or the
    reason of a ``FetchFailed``."""

    later: dict[str, Page | str] = field(default_factory=dict)

    async def send(self, hop: Hop) -> Replayed:
        url = hop.url.text
        answer = self.later.get(url) if url in self.urls_asked() else None
        if isinstance(answer, str):
            self.asked.append(hop)
            raise connector_api.FetchFailed(answer)
        if answer is not None:
            self.pages[url] = answer
        return await super().send(hop)


def site(
    pages: Mapping[str, Page],
    config: Mapping[str, Any] | None = None,
    later: Mapping[str, Page | str] | None = None,
    **settings: Any,
) -> Web:
    """``/`` links ``/p``, and both are known pages of the source."""
    whole = addressed({"/": html("/p", title="Home")} | dict(pages))
    w = web(
        whole,
        config,
        max_item_bytes=LIMIT,
        answers={"inside.test": (PRIVATE,)},
        transport_type=Answering,
        **settings,
    )
    assert isinstance(w.transport, Answering)
    w.transport.later.update(later or {})
    w.view.add(f"{SITE}/", PAGE)
    return w


def ref(text_: str = PAGE) -> connector_api.ItemRef:
    return connector_api.ItemRef(text_, "site.test/p", None)


@pytest.fixture
def gets(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int | None]]:
    """Each request for a page through the polite fetcher: its address and ``max_redirects``."""
    calls: list[tuple[str, int | None]] = []
    real = PoliteFetcher.get

    async def recorded(self: PoliteFetcher, url: WebUrl, **given: Any) -> Any:
        if url.path != "/robots.txt":
            calls.append((url.text, given.get("max_redirects")))
        return await real(self, url, **given)

    monkeypatch.setattr(polite_fetch.PoliteFetcher, "get", recorded)
    return calls


async def steps(w: Web) -> tuple[list[PageOutcome], Any]:
    crawl = w.crawl()
    await crawl.start()
    found = []
    while (outcome := await crawl.step()) is not None:
        found.append(outcome)
    return found, crawl


# --- criterion 2: each reason ---

HOPS = {f"/h{n}": redirect(f"/h{n + 1}") for n in range(1, 6)} | {"/h6": html(title="End")}
# The pages, the reason counted beside ``redirected``, and how often the page is asked in a pass.
TARGETS: dict[str, tuple[dict[str, Page], str, int]] = {
    "a private address": ({"/p": redirect(INSIDE)}, "fetch_refused", 2),
    "a private address, written out": (
        {"/p": redirect(f"https://{PRIVATE}/x")},
        "fetch_refused",
        2,
    ),
    "a port that is not allowed": ({"/p": redirect(f"{SITE}:8443/x")}, "fetch_refused", 2),
    "from https to http": ({"/p": redirect("http://site.test/x")}, "fetch_refused", 1),
    "no URL": ({"/p": redirect("http://[x]/")}, "fetch_refused", 1),
    "a user name": ({"/p": redirect("https://user:pw@site.test/x")}, "fetch_refused", 1),
    "a loop": ({"/p": redirect("/q"), "/q": redirect("/p")}, "fetch_refused", 1),
    "itself": ({"/p": redirect("/p")}, "fetch_refused", 1),
    "six hops": ({"/p": redirect("/h1")} | HOPS, "fetch_refused", 1),
    "refused at the second hop": (
        {"/p": redirect("/q"), "/q": redirect(INSIDE)},
        "fetch_refused",
        2,
    ),
    "over the limit": ({"/p": redirect("/big"), "/big": BIG}, "too_large", 2),
    "over the limit at the second hop": (
        {"/p": redirect("/q"), "/q": redirect("/big"), "/big": BIG},
        "too_large",
        2,
    ),
}
EACH = pytest.mark.parametrize("case", TARGETS)


def nothing_was_sent_out(w: Web) -> None:
    """Every request went to the site itself, at its public address."""
    assert all(url.startswith(f"{SITE}/") for url in w.asked())
    assert {str(sent.address) for sent in w.transport.sent} == {FAKE_PUBLIC_ADDRESS}


async def assert_gone(w: Web, connector: Any) -> None:
    with pytest.raises(connector_api.ItemGone):
        await connector.permissions(w.source, ref())
    with pytest.raises(connector_api.ItemGone):
        await connector.fetch(w.source, ref())


@EACH
async def test_changes_reports_it_deleted(case: str) -> None:
    pages, _, asked = TARGETS[case]
    w = site(pages)
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
    assert changes == {f"{SITE}/": "added", PAGE: "deleted"}
    assert batches[-1].partial is True  # criterion 5
    assert w.asked().count(PAGE) == asked
    await assert_gone(w, connector)
    nothing_was_sent_out(w)


@EACH
async def test_the_report_counts_both(case: str) -> None:
    """Criterion 5: no ``redirect_out_of_scope``, although no rule includes ``INSIDE``."""
    pages, reason, _ = TARGETS[case]
    w = site(pages)
    found, crawl = await steps(w)
    assert [outcome.kind for outcome in found] == ["item", "redirected"]
    assert found[1].revision is None
    report = crawl.report()
    assert report.counts == {"redirected": 1, reason: 1}
    assert (report.complete, report.transient) == (False, False)


@EACH
@pytest.mark.parametrize("depth", [5, 0], ids=["in the pass", "asked by itself"])
async def test_discover_leaves_it_out(case: str, depth: int) -> None:
    """With ``max_depth`` 0 the pass does not reach the page: it is asked as a known one."""
    pages, _, asked = TARGETS[case]
    w = site(pages, {"max_depth": depth})
    connector = w.connector()
    found = await connector.discover(w.source)
    assert [item.ref.external_id for item in found.items] == [f"{SITE}/"]
    assert found.partial is True
    assert w.asked().count(PAGE) == asked
    await assert_gone(w, connector)
    nothing_was_sent_out(w)


@EACH
async def test_fetch_and_permissions_by_themselves(case: str) -> None:
    w = site(TARGETS[case][0])
    with pytest.raises(connector_api.ItemGone):
        await w.connector().permissions(w.source, ref())
    with pytest.raises(connector_api.ItemGone):
        await w.connector().fetch(w.source, ref())
    nothing_was_sent_out(w)


async def test_a_second_answer_that_redirects_elsewhere_counts() -> None:
    """The page itself redirects, wherever to. That target was not asked for and is not offered."""
    pages = {"/p": redirect(INSIDE), "/to": html(title="To")}
    w = site(pages, later={PAGE: redirect("/to")})
    found, crawl = await steps(w)
    assert [outcome.kind for outcome in found] == ["item", "redirected"]
    assert crawl.report().counts == {"redirected": 1, "fetch_refused": 1}
    assert f"{SITE}/to" not in w.asked()


def test_the_reasons_that_follow_a_redirect() -> None:
    named = {reason for reason in REFUSED_REASONS if reason.startswith("redirect_")}
    assert named == page_policy.AFTER_REDIRECT


# --- criterion 3: the page's own address is refused ---

FAR = f"{OTHER}:8443/p"


def shut_host(w: Web) -> None:
    resolver = w.source.fetcher._resolver
    assert isinstance(resolver, FakeResolver)
    resolver.answers["other.test"] = (PRIVATE,)


def shut_port(w: Web) -> None:
    fetcher = w.source.fetcher
    fetcher._policy = dataclasses.replace(fetcher._policy, ports=frozenset({443}))


def own_address_refused(shut: Callable[[Web], None], **config: Any) -> Web:
    """``FAR`` is refused from the moment its robots.txt was read."""
    include = [{"host": "site.test"}, {"host": "other.test", "port": 8443}]
    pages = {"/": html(FAR, title="Home"), FAR: html(title="Far")}
    w = site(
        pages,
        {"include": include} | config,
        fetch_ports=[443, 8443],
    )
    w.view.items.pop(PAGE)
    w.view.add(FAR)
    changing(w).before[f"{OTHER}:8443/robots.txt"] = lambda: shut(w)
    return w


SHUT = pytest.mark.parametrize("shut", [shut_host, shut_port])


@SHUT
async def test_its_own_address_is_refused(
    shut: Callable[[Web], None], gets: list[tuple[str, int | None]]
) -> None:
    w = own_address_refused(shut)
    connector = w.connector()
    batches, _ = await drain(connector, w.source)
    changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
    assert changes == {f"{SITE}/": "added"}
    assert batches[-1].partial is True
    assert gets == [(f"{SITE}/", None), (FAR, None), (FAR, 0)]
    assert FAR not in w.asked()
    with pytest.raises(connector_api.PermissionUnknown):
        await connector.permissions(w.source, ref(FAR))
    with pytest.raises(PageUnavailable):
        await connector.fetch(w.source, ref(FAR))
    assert FAR not in w.asked()


@SHUT
async def test_the_report_of_such_a_page(shut: Callable[[Web], None]) -> None:
    found, crawl = await steps(own_address_refused(shut))
    assert [outcome.kind for outcome in found] == ["item", "refused"]
    assert crawl.report().counts == {"fetch_refused": 1}
    assert crawl.partial is True


@SHUT
@pytest.mark.parametrize("depth", [5, 0], ids=["in the pass", "asked by itself"])
async def test_the_listing_of_such_a_page(shut: Callable[[Web], None], depth: int) -> None:
    w = own_address_refused(shut, max_depth=depth)
    listed = {i.ref.external_id: i for i in (await w.connector().discover(w.source)).items}
    assert set(listed) == {f"{SITE}/", FAR}
    assert (listed[FAR].status, listed[FAR].reason) == ("skipped", "fetch_refused")
    assert listed[FAR].ref.source_revision is None


# --- criterion 4: every other result of the second request ---

FIRST = {"refused": redirect(INSIDE), "too_large": BIG}
SECOND: dict[str, Page | str] = {
    "no connection": "connect",
    "a timeout": "timeout",
    "no TLS": "tls",
    "200": html("/more", title=CANARY),
    "200 as noindex": html(head='<meta name="robots" content="noindex">'),
    "304 without a target": status(304),
    "404": status(404),
    "401": status(401),
    "503": status(503),
    "a long wait": status(503, (("Retry-After", "100000"),)),
    "over the limit": BIG,
}


@pytest.mark.parametrize("second", SECOND)
@pytest.mark.parametrize("kind", FIRST)
async def test_another_second_answer_changes_nothing(kind: str, second: str) -> None:
    w = site({"/p": FIRST[kind]}, later={PAGE: SECOND[second]})
    found, crawl = await steps(w)
    assert [outcome.kind for outcome in found] == ["item", kind]
    assert found[1].revision == ("too_large" if kind == "too_large" else None)
    assert (found[1].title, found[1].content) == (None, None)
    report = crawl.report()
    assert report.counts == {page_policy.REASON_OF[kind]: 1}
    assert (report.complete, report.transient) == (False, False)
    assert w.asked().count(PAGE) >= 2


async def test_a_page_that_is_too_large_itself_stays() -> None:
    w = site({"/p": BIG})
    found, _ = await steps(w)
    assert [outcome.kind for outcome in found] == ["item", "too_large"]
    assert w.asked().count(PAGE) == 2


async def test_the_time_of_what_was_seen() -> None:
    """A deletion was seen with the second answer; what stays was seen with the first."""
    config = {"min_delay_seconds": 7}
    for later, kind, waited in (({}, "redirected", 7), ({PAGE: "tls"}, "refused", 0)):
        w = site({"/p": redirect(INSIDE)}, config, later)
        found, _ = await steps(w)
        assert found[1].kind == kind
        assert (found[1].observed_at - found[0].observed_at).total_seconds() == 7 + waited


# --- criterion 6: polite ---


@pytest.mark.parametrize("robots", ["Allow: /", "Crawl-delay: 9"])
async def test_the_second_request_waits(robots: str) -> None:
    w = site(
        {"/p": redirect(INSIDE), "/robots.txt": text(f"User-agent: *\n{robots}\n")},
        {"min_delay_seconds": 4},
    )
    await steps(w)
    times = [at for url, at, _ in w.transport.timeline if url == PAGE]
    assert [b - a for a, b in itertools.pairwise(times)] == [9 if "9" in robots else 4]


async def test_its_failures_count_for_a_host_that_is_given_up() -> None:
    names = ("/p", "/p2", "/p3")
    pages = {"/": html(*names, title="Home")} | dict.fromkeys(names, redirect(INSIDE))
    down = status(503, body=b"down " * 700)  # with a body, which is read within the limit
    w = site(pages, later={SITE + name: down for name in names})
    found, crawl = await steps(w)
    assert [outcome.kind for outcome in found] == ["item", "refused", "refused", "unavailable"]
    # the first answer and three attempts, the first answer and two, nothing
    assert [w.asked().count(SITE + name) for name in names] == [4, 3, 0]
    assert crawl.report().counts == {"fetch_refused": 2, "host_unavailable": 1}


@pytest.mark.parametrize(
    "answer",
    [
        html(title="P"),
        html(head='<meta name="robots" content="noindex">'),
        status(404),
        status(403),
        status(500),
        status(503),
        redirect("/to"),
        redirect("https://far.test/x"),
        redirect("/%2e/p"),
    ],
    ids=["item", "noindex", "404", "403", "500", "503", "moved", "away", "itself"],
)
async def test_no_other_page_is_asked_twice(
    answer: Page, gets: list[tuple[str, int | None]]
) -> None:
    more = {"/to": html(title="To"), "https://far.test/x": html(), f"{SITE}/%2e/p": html()}
    w = site({"/p": answer} | more)
    await steps(w)
    assert [call for call in gets if call[0] == PAGE] == [(PAGE, None)]
    assert all(most is None for _, most in gets)


async def test_a_page_that_does_not_answer_is_not_asked_again(
    gets: list[tuple[str, int | None]],
) -> None:
    w = site({"/p": html()})
    changing(w).failing[PAGE] = "connect"
    await steps(w)
    assert gets == [(f"{SITE}/", None), (PAGE, None)]


@pytest.mark.parametrize("kind", FIRST)
async def test_a_host_that_stops_answering_does_not_keep_the_pass(kind: str) -> None:
    """The amendment of M12-53: such known pages do not count towards ``MAX_FAILED_PAGES``, and the
    back-offs of the fetcher bound them. Each answers once and never again, and so does ``/``."""
    names = [f"/k{n:02}" for n in range(40)]
    pages = dict.fromkeys(names, FIRST[kind])
    later = {SITE + name: "timeout" for name in ("/", *names)}
    w = site(pages, {"max_depth": 0}, later=later)
    w.view.items.pop(PAGE)
    w.view.add(*(SITE + name for name in names))
    found = await w.connector().discover(w.source)
    listed = {item.ref.external_id: item.status for item in found.items}
    assert {url for url, state in listed.items() if state == "skipped"} >= {SITE + n for n in names}
    most = politeness_calc.MAX_CONSECUTIVE_BACKOFFS
    assert sum(w.clock.slept) <= sum(politeness_calc.backoff(0, n) for n in range(1, most + 1))
    assert len([url for url in w.asked() if "/k" in url]) <= most + 2


# --- at the bound of M12-68, and a transient pass ---


@pytest.mark.parametrize("target", [INSIDE.replace("inside.test", PRIVATE), "/big"])
async def test_at_the_bound(target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The room of ``/ol`` is free for the next new page, and nothing is kept or taken for the
    target. A new page that redirects so is reported to nobody and counted all the same."""
    pages = {"/": html("/new", "/ol", "/n0", "/n1", title="Home"), "/big": BIG}
    pages |= {"/new": redirect(target), "/ol": redirect(target)}
    pages |= {"/n0": html(title="N0"), "/n1": html(title="N1")}
    w = full(monkeypatch, pages, ["/", "/ol"], max_item_bytes=LIMIT)
    found, crawl = await steps(w)
    kinds = {outcome.url.path: (outcome.kind, outcome.silent) for outcome in found}
    assert kinds["/new"] == ("redirected", True)
    assert kinds["/ol"] == ("redirected", False)
    reason = "too_large" if target == "/big" else "fetch_refused"
    counts = crawl.report().counts
    assert (counts["redirected"], counts[reason]) == (2, 2)
    seen = await by_changes(w)
    assert (seen.items, seen.deleted) == ({"/", "/n0"}, {"/ol"})
    seen = await by_discover(w)
    assert (seen.items, seen.skipped) == ({"/", "/n0"}, set())
    assert cost("/n0") == cost("/ol")


async def test_a_transient_pass_reports_it_all_the_same() -> None:
    """The amendment of 2026-12-24, 3: ``changes`` says what the page itself answered; nothing is
    concluded from the page behind the robots.txt that cannot be read."""
    away = f"{OTHER}/b"
    pages = {"/": html(away, "/p"), "/p": redirect(INSIDE), away: html(title="B")}
    w = site(pages | {f"{OTHER}/robots.txt": status(500)}, {"include": BOTH})
    w.view.add(away)
    batches, _ = await drain(w.connector(), w.source)
    changes = {c.external_id: c.kind for batch in batches for c in batch.changes}
    assert changes == {f"{SITE}/": "added", PAGE: "deleted"}
    with pytest.raises(CrawlIncomplete):
        await w.connector().discover(w.source)


# --- through the engine (criteria 1 and 7) ---

CHANGED: dict[str, dict[str, Page]] = {
    "a private address": {"/p": redirect(f"https://{PRIVATE}/{CANARY}")},
    "a port": {"/p": redirect(f"{SITE}:8443/{CANARY}")},
    "to http": {"/p": redirect(f"http://site.test/{CANARY}")},
    "too large": {"/p": redirect(f"/{CANARY}"), f"/{CANARY}": BIG},
}


@pytest.mark.parametrize("case", CHANGED)
async def test_the_next_sync_deletes_it_and_leaves_no_trace(
    start: Start,
    case: str,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    pages = {"/": html("/p", title="Home"), "/p": html(title="Stored")}
    async with start(pages, max_item_bytes=LIMIT) as e:
        await e.sync()
        assert await e.live() == await e.shown() == {"/", "/p"}
        e.put(CHANGED[case])
        await e.sync()  # and no reconcile
        assert await e.live() == await e.shown() == {"/"}
        tables = await e.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        held = [str(await e.rows(f'SELECT * FROM "{name}"')) for (name,) in tables]
        assert any("Stored" in table for table in held)
        e.put({"/p": html(title="Stored")})
        await e.sync()
        assert await e.live() == await e.shown() == {"/", "/p"}
    logging.getLogger("brain").debug("a probe")
    captured = capsys.readouterr()
    logged = "".join(f"{x.getMessage()} {x.exc_text} {x.__dict__}" for x in caplog.records)
    assert "a probe" in logged
    assert "fetch refused" in logged  # the fetch layer says that, with its reason alone
    for said in (*held, logged, captured.out, captured.err):
        assert CANARY not in said
        assert PRIVATE not in said


async def test_a_page_whose_own_address_is_refused_waits_for_a_reconcile(start: Start) -> None:
    """Criterion 3: the pass saw nothing of it. A reconcile reads unknown and hides it."""
    away = f"{OTHER}/p"
    pages = {"/": html(away, title="Home"), away: html(title="Far")}

    def shut_after_robots(e: Engine) -> None:
        resolver = e.w.source.fetcher._resolver
        assert isinstance(resolver, FakeResolver)
        resolver.answers["other.test"] = (FAKE_PUBLIC_ADDRESS,)
        changing(e.w).before[f"{OTHER}/robots.txt"] = lambda: shut_host(e.w)

    async with start(pages, {"include": BOTH}) as e:
        await e.sync()
        assert await e.shown() == {"/", away}
        e.asked_by()
        shut_after_robots(e)
        await e.sync()
        assert await e.live() == await e.shown() == {"/", away}
        shut_after_robots(e)
        await e.reconcile()
        assert await e.live() == {"/", away}
        assert await e.shown() == {"/"}
        assert away not in e.asked_by()
