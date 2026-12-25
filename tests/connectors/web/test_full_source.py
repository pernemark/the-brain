"""A source at the bound of what its known pages may take (``docs/work/M12-68.md``): what a pass
reports and lists then. ``test_full_source_engine.py`` has what the catalog holds afterwards, and
``test_full_source_moves.py`` the redirects and the passes that a new connector goes on with.

The bound is lowered to the pages of the test. Synthetic pages under ``.test`` only.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from brain.connectors.web import budget_calc
from brain.connectors.web.url_policy import WebUrl, normalise
from brain.core import connector_api

from .crawl_support import ROBOTS_OPEN, SHUT, SITE, Page, drain, html, status, text, web
from .full_support import (
    BOTH_RUNS,
    Run,
    bound,
    by_changes,
    by_discover,
    cost,
    full,
    left_out,
)
from .known_support import addressed, changing

pytestmark = pytest.mark.anyio

NEW = {f"/n{n}": html(title=f"N{n}") for n in range(4)}


def test_a_known_page_costs_what_it_costs_a_pass() -> None:
    for address in (f"{SITE}/", f"{SITE}/" + "x" * 2000):
        url = normalise(address)
        assert isinstance(url, WebUrl)
        assert budget_calc.charge_known(address) == budget_calc.charge(url) == cost(address)
    assert budget_calc.KNOWN_URL_BYTES > 4 * budget_calc.CRAWL_URL_BYTES


# --- what is left out, and that it is seen (decisions 2 to 4 and 7) ---


@BOTH_RUNS
async def test_new_pages_are_taken_in_until_the_bound(
    run: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 7: both answers are ``partial``, and one warning gives the number."""
    caplog.set_level(logging.DEBUG)
    w = full(monkeypatch, {"/": html(*NEW)} | NEW, ["/"], room=2 * cost("/n0"))
    seen = await run(w)
    assert seen.items == {"/", "/n0", "/n1"}
    assert not seen.deleted | seen.skipped
    assert seen.partial is True
    assert set(w.asked()) >= {SITE + path for path in NEW}  # read all the same
    for record in caplog.records:
        assert SITE not in str(record.__dict__)
        assert "/n2" not in str(record.__dict__)
    assert [r.__dict__["fields"]["source_id"] for r in caplog.records] == [str(w.source.id)]
    assert left_out(caplog) == [2]


@BOTH_RUNS
@pytest.mark.parametrize("over", [0, 1])
async def test_the_bound_to_the_byte(run: Run, over: int, monkeypatch: pytest.MonkeyPatch) -> None:
    w = full(monkeypatch, {"/": html("/n0")} | NEW, ["/"], room=cost("/n0") - over)
    seen = await run(w)
    assert ("/n0" in seen.items) is (over == 0) is not seen.partial


@BOTH_RUNS
async def test_nothing_is_said_when_nothing_is_left_out(
    run: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A source at the bound whose site has nothing new."""
    w = full(monkeypatch, {"/": html("/n0")} | NEW, ["/", "/n0"])
    seen = await run(w)
    assert (seen.items, seen.partial) == ({"/", "/n0"}, False)
    assert not caplog.records


@BOTH_RUNS
async def test_a_partial_batch_says_so_from_the_page_on(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = full(monkeypatch, {"/": html("/n0", "/n1")} | NEW, ["/", "/n0"], batch_pages=1)
    batches, _ = await drain(w.connector(), w.source)
    assert [batch.partial for batch in batches] == [False, False, True, True]


@BOTH_RUNS
async def test_only_a_page_with_a_revision_takes_room(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Decision 2: an address that was only ever listed ``skipped`` is neither counted nor held."""
    w = full(monkeypatch, {"/": html("/n0", "/n1")} | NEW, ["/"], room=cost("/n0"))
    w.view.add(*(SITE + path for path in ("/n1", "/n2", "/n3")), revision=None)
    seen = await run(w)
    assert (seen.items, seen.partial) == ({"/", "/n0"}, True)


@BOTH_RUNS
async def test_a_page_that_was_deleted_comes_back_when_there_is_room(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 2."""
    for room, back in ((cost("/n0") - 1, False), (cost("/n0"), True)):
        w = full(monkeypatch, {"/": html("/n0")} | NEW, ["/"], room=room)
        w.view.delete(f"{SITE}/n0")
        assert ("/n0" in (await run(w)).items) is back


@BOTH_RUNS
async def test_long_addresses_reach_the_bound_with_fewer_pages(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 8."""
    taken = {}
    for length in (10, 1500):
        names = [f"/{n}" + "x" * length for n in range(12)]
        pages = {path: html(title=path) for path in names}
        w = full(monkeypatch, {"/": html(*names)} | pages, ["/"], room=20_000)
        taken[length] = len((await run(w)).items) - 1
    assert taken == {10: 10, 1500: 1}


@BOTH_RUNS
async def test_a_source_over_the_bound_keeps_every_page(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 8."""
    known = ["/", "/n0", "/n1"]
    w = full(monkeypatch, {"/": html(*NEW)} | NEW, known, room=-cost("/n0", "/n1"))
    seen = await run(w)
    assert (seen.items, seen.deleted) == (set(known), set())


@pytest.mark.parametrize("known", [[], ["/gone"]])
async def test_an_address_the_source_does_not_hold_and_that_is_gone(
    known: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 7: no ``deleted`` for it, which would only leave a row. One it holds goes."""
    head = '<meta name="robots" content="noindex">'
    pages = {
        "/": html("/gone", "/shut", "/no", "/moved", "/copy"),
        "/gone": status(404),
        "/shut": status(403),
        "/no": html(head=head),
        "/moved": Page(301, (("Location", "/"),)),
        "/copy": html("/gone", "/shut", "/no", "/moved", "/copy"),
    }
    w = full(monkeypatch, pages, ["/", *known])
    w.view.delete(f"{SITE}/shut")
    assert (await by_changes(w)).deleted == set(known)
    w.view.add(f"{SITE}/no", revision=None)  # live, though without a revision
    assert (await by_changes(w)).deleted == {*known, "/no"}


async def test_an_ordinary_source_reports_every_address_that_is_gone() -> None:
    w = web({f"{SITE}/": html("/gone"), f"{SITE}/gone": status(404)})
    assert (await by_changes(w)).deleted == {"/gone"}


# --- pages without a readable body ---


@BOTH_RUNS
async def test_a_page_that_is_too_large_needs_a_place(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is reported under its marker revision. Left out, it still says that its links were not
    read: the pass is incomplete, and a known page that only it links stays."""
    pages = {"/": html("/big"), "/big": text("x" * 3000), "/far": html(title="Far")}
    w = full(monkeypatch, pages, ["/", "/far"], max_item_bytes=2000)
    seen = await run(w)
    assert "/big" not in seen.items | seen.skipped
    assert seen.partial is True
    if run is by_discover:
        assert seen.items == {"/", "/far"}
    w = full(monkeypatch, pages, ["/", "/far"], cost("/big"), max_item_bytes=2000)
    assert "/big" in (await run(w)).items


async def test_an_address_listed_without_a_revision_takes_no_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision 3: one that a budget cut from the pass, and a request that was refused."""
    refused = f"{SHUT}/x"
    pages = {"/": html(refused, "/n0", "/n1"), refused: html(title="Shut")} | NEW
    include = [{"host": "site.test"}, {"host": "shut.test"}]
    w = full(monkeypatch, pages, ["/"], room=cost("/n0"), max_pages=3, include=include)
    seen = await by_discover(w)
    assert seen.items == {"/", "/n0"}
    assert seen.skipped == {refused, "/n1"}


# --- what a pass without a limit asks (criterion 8) ---


@BOTH_RUNS
async def test_an_ordinary_source_makes_no_look_up(run: Run) -> None:
    w = web(addressed({"/": html(*NEW)} | NEW))
    w.view.add(f"{SITE}/", f"{SITE}/n0")
    seen = await run(w)
    assert (len(seen.items), seen.partial) == (5, False)
    assert w.view.lookups == []
    assert w.view.reads == 2  # the known pages, and that there are no more


@BOTH_RUNS
@pytest.mark.parametrize("short", [0, 1])
async def test_a_look_up_comes_only_when_a_pass_could_reach_the_bound(
    run: Run, short: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    room = budget_calc.CRAWL_URL_BYTES - short
    w = full(monkeypatch, {"/": html(*NEW)} | NEW, ["/"], room=room)
    assert len((await run(w)).items) == 5
    assert bool(w.view.lookups) is bool(short)


@BOTH_RUNS
async def test_the_addresses_are_looked_up_a_batch_at_a_time(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each address once, with those that wait behind it, and never more than the view takes."""
    monkeypatch.setattr(connector_api, "MAX_KNOWN_LOOKUP", 3)
    names = [f"/p{n}" for n in range(7)]
    pages = {path: html(*names, title=path) for path in names}
    w = full(monkeypatch, {"/": html(*names)} | pages, ["/"])
    await run(w)
    asked = [[one.removeprefix(SITE) for one in ids] for ids in w.view.lookups]
    assert asked == [["/"], names[:3], names[3:6], names[6:]]


@BOTH_RUNS
async def test_a_source_without_a_view_has_no_bound(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As in the contract kit. ``discover`` needs a view only after an incomplete pass."""
    w = web(addressed({"/": html(*NEW)} | NEW))
    w.source = replace(w.source, known=connector_api.KnownItems(w.source.id))
    bound(monkeypatch, 0)
    seen = await run(w)
    assert (len(seen.items), seen.partial) == (5, False)


@BOTH_RUNS
async def test_a_view_that_cannot_count_ends_the_pass_before_its_first_request(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connector_api, "MAX_KNOWN_PAGE", 1)
    for cut_after in (0, 1):
        w = full(monkeypatch, {"/": html(*NEW)} | NEW, ["/", "/n0"])
        w.view.cut_after = cut_after
        with pytest.raises(connector_api.KnownItemsUnavailable):
            await run(w)
        assert w.asked() == []


async def test_a_look_up_that_fails_loses_no_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """The view fails before the address is taken from the queue: the same connector goes on with
    the pass from the same checkpoint."""
    w = full(monkeypatch, {"/": html("/n0", "/n1")} | NEW, ["/", "/n0", "/n1"], batch_pages=1)
    connector = w.connector()
    first = await connector.changes(w.source, None)
    whole, w.view.items = w.view.items, {}

    async def fail(external_ids: tuple[str, ...]) -> dict[str, connector_api.KnownItem]:
        raise connector_api.KnownItemsUnavailable

    with monkeypatch.context() as patch:
        patch.setattr(w.view, "lookup", fail)
        with pytest.raises(connector_api.KnownItemsUnavailable):
            await connector.changes(w.source, first.next_checkpoint)
    w.view.items = whole
    seen = await by_changes(w, connector, first.next_checkpoint.value)
    assert (seen.items, seen.partial) == ({"/n0", "/n1"}, False)
    assert w.asked().count(f"{SITE}/") == 1


# --- a pass that saw the whole site, and links (decisions 4, 5 and 8) ---


async def test_a_complete_pass_over_a_full_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 4: ``/lost`` has no link left and goes; it is not asked for. The only link of
    ``/deep`` is on a page that was left out, and it stays."""
    pages = {"/": html("/n0"), "/n0": html("/deep"), "/deep": html(title="Deep")}
    w = full(monkeypatch, pages | {"/lost": html(title="Lost")}, ["/", "/deep", "/lost"])
    seen = await by_discover(w)
    assert (seen.items, seen.skipped, seen.partial) == ({"/", "/deep"}, set(), True)
    assert f"{SITE}/lost" not in w.asked()


@BOTH_RUNS
@pytest.mark.parametrize("order", [("/copy", "/doc"), ("/doc", "/copy")])
async def test_a_new_copy_of_a_known_page(
    run: Run, order: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Criterion 5: read before the page and read after it."""
    same = html("/deep", title="Doc")
    pages = {"/": html(*order), "/doc": same, "/copy": same, "/deep": html(title="Deep")}
    w = full(monkeypatch, pages, ["/", "/doc", "/deep"])
    seen = await run(w)
    assert (seen.items, seen.deleted) == ({"/", "/doc", "/deep"}, set())
    assert seen.partial is (order[0] == "/copy")  # else it is a duplicate, and no page is missing


@BOTH_RUNS
async def test_a_new_copy_that_fits_is_the_item(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first page of the content that the source holds or takes in."""
    same = html(title="Doc")
    pages = {"/": html("/copy", "/doc"), "/doc": same, "/copy": same}
    w = full(monkeypatch, pages, ["/", "/doc"], room=cost("/copy"))
    seen = await run(w)
    assert seen.items == {"/", "/copy"}
    assert seen.deleted == ({"/doc"} if run is by_changes else set())


async def test_a_known_page_asked_by_itself_beside_a_new_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 5: the pass is cut, and only the reconcile's own question reaches ``/doc``."""
    same = html(title="Doc")
    pages = {"/": html("/copy", "/deep"), "/copy": same, "/deep": html("/deeper"), "/doc": same}
    w = full(monkeypatch, pages, ["/", "/deep", "/doc"], max_depth=1)
    seen = await by_discover(w)
    assert seen.items == {"/", "/deep", "/doc"}
    assert seen.skipped == {"/deeper"}


@BOTH_RUNS
async def test_the_links_of_equal_content_are_followed_once(
    run: Run, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Criterion 5: fifty equal new pages, each left out, with relative links."""
    names = [f"/s{n:02d}/" for n in range(50)]
    pages = {path: html("deep", title="Same") for path in names} | {"/": html(*names)}
    pages |= {f"{path}deep": html(title=path) for path in names}
    w = full(monkeypatch, pages, ["/"])
    assert (await run(w)).items == {"/"}
    deep = [url for url in w.asked() if url.endswith("deep")]
    assert deep == [f"{SITE}/s00/deep"]
    assert left_out(caplog) == [51]


async def test_the_pass_offers_the_same_with_and_without_a_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What a step follows never depends on the catalog: a checkpoint counts the steps."""
    pages = {"/": html("/a/", "/b/", "/n0")} | NEW
    pages |= {f"/{x}/": html("deep", "/n1", title="Same") for x in "ab"}
    pages |= {f"/{x}/deep": html(title=x) for x in "ab"}
    asked = []
    for known in (["/"], ["/", "/a/"], ["/", "/b/"], ["/", *pages]):
        w = full(monkeypatch, pages, known)
        await by_changes(w)
        asked.append(w.asked())
    ordinary = web(addressed({"/robots.txt": ROBOTS_OPEN} | pages))
    await by_changes(ordinary)
    assert asked == [ordinary.asked()] * 4


# --- the page that takes the place of one that changed (decision 5; M12-53, amendment 3) ---


def between(*copies: str) -> dict[str, Page]:
    """``/first`` and ``copies`` hold the same. Then two known pages fail in a row, the pass asks
    for ``/first`` again between them (M12-53 decision 3), and it holds something else by then."""
    same = html(title="Same")
    pages = {"/": html("/first", *copies, "/end"), "/end": html("/cut")}
    return pages | dict.fromkeys(("/first", *copies), same)


@pytest.mark.parametrize(
    ("known", "room", "heir"),
    [
        (["/two"], 0, "/two"),  # a known page before a new one that was read first
        (["/two"], 9000, "/two"),
        ([], 0, None),
        ([], cost("/one"), "/one"),  # else the first new one that fits
    ],
)
async def test_the_heir_of_a_page_that_changed(
    known: list[str],
    room: int,
    heir: str | None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pages = between("/one", "/two") | {f"/z{n}": status(503) for n in range(2)}
    held = ["/first", "/", "/end", *known, "/z0", "/z1"]
    seeds = [{"url": f"{SITE}/first"}, {"url": f"{SITE}/"}]  # the first page of the host is asked
    w = full(monkeypatch, pages, held, room=room, max_depth=1, seeds=seeds)
    changing(w).before[f"{SITE}/z0"] = lambda: w.transport.pages.update(
        {f"{SITE}/first": html(title="Other")}
    )
    seen = await by_discover(w)
    assert w.asked().count(f"{SITE}/first") == 2
    assert "/first" in seen.items
    assert seen.items & {"/one", "/two"} == ({heir} if heir else set())
    assert left_out(caplog) == ([] if heir else [2])


@pytest.mark.parametrize(
    "again", [html(title="Other"), status(503), status(404)], ids=["200", "503", "404"]
)
async def test_a_page_left_out_stays_out_when_it_is_asked_again(
    again: Page, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It sets the back-offs back as any page that could be read, and is not listed, whether it
    answers or fails by then."""
    pages = {"/new": html(title="New"), "/": html("/cut"), "/z0": status(503)}
    pages |= {"/z1": status(503), "/z2": html(title="Z")}
    seeds = [{"url": f"{SITE}/new"}, {"url": f"{SITE}/"}]
    w = full(monkeypatch, pages, ["/", "/z0", "/z1", "/z2"], max_depth=0, seeds=seeds)
    changing(w).before[f"{SITE}/z0"] = lambda: w.transport.pages.update({f"{SITE}/new": again})
    seen = await by_discover(w)
    assert w.asked().count(f"{SITE}/new") > 1
    assert "/new" not in seen.items | seen.skipped
    assert "/z2" in (seen.skipped if again.status == 503 else seen.items)  # the host is given up
    assert left_out(caplog) == [1]
