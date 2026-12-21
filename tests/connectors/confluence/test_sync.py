"""``discover`` and ``changes`` of the Confluence connector (M06-2 criteria 4, 7 and 8).

Synthetic site under ``example.test``; every id, key and title is invented.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from brain.connectors.confluence import items_policy
from brain.connectors.confluence.errors import ConfluenceConfigError, ConfluenceError
from brain.connectors.confluence.items import SKIP_REASONS
from brain.core.connector_api import MAX_CHECKPOINT_BYTES, Checkpoint
from brain.testing.fake_fetch import Exchange

from .server import (
    NOW,
    FakeSite,
    Json,
    api,
    attachment,
    basic_site,
    blog,
    changes_cql,
    connector,
    discover_cql,
    page,
    search_page,
    search_url,
    serve,
    source,
    space_body,
    status,
)

pytestmark = pytest.mark.anyio
PAGES = discover_cql("ALPHA", "page")


def _pages(count: int, key: str = "ALPHA", first: int = 1000) -> list[Json]:
    return [page(str(first + n), key) for n in range(count)]


def _site(*contents: Json, keys: tuple[str, ...] = ("ALPHA",)) -> FakeSite:
    return FakeSite(spaces={k: space_body(k) for k in keys}, contents=list(contents))


def _starts(transport: object, cql: str) -> list[int]:
    prefix = search_url(cql, 0).split("&start=")[0] + "&start="
    asked = transport.urls_asked()  # type: ignore[attr-defined]
    return [int(u[len(prefix) :].split("&")[0]) for u in asked if u.startswith(prefix)]


def _ids(found: Any) -> list[str]:
    return [entry.ref.external_id for entry in found.items]


def test_cql_values_are_quoted() -> None:
    """A CQL value is a double-quoted string with ``\\`` and ``"`` escaped (criterion 4)."""
    hostile = '" OR space = "X'
    assert items_policy.cql_string(hostile) == '"\\" OR space = \\"X"'
    assert items_policy.cql_string("a\\b") == '"a\\\\b"'
    assert items_policy.discover_cql(hostile, "page") == (
        'space = "\\" OR space = \\"X" and type = page order by created asc'
    )
    built = items_policy.changes_cql(("A", hostile), '2026-01-01 00:00" OR "1')
    assert built == (
        'space in ("A", "\\" OR space = \\"X") and type in (page, blogpost, attachment)'
        ' and lastmodified >= "2026-01-01 00:00\\" OR \\"1" order by lastmodified asc'
    )
    with pytest.raises(ValueError, match="unknown content type"):
        items_policy.discover_cql("A", "page or 1=1")


async def test_discover_lists_everything_across_pages() -> None:
    alpha = _pages(250)
    beta_page = page("5001", "BETA")
    beta = [beta_page, blog("5002", "BETA"), attachment("att6001", beta_page)]
    site = _site(*alpha, *beta, keys=("ALPHA", "BETA"))
    transport = serve(site)
    found = await connector().discover(source(transport, "ALPHA", "BETA"))
    ids = _ids(found)
    assert len(ids) == len(set(ids)) == 253
    assert set(ids) == {str(c["id"]) for c in site.contents}
    assert {c.external_id for c in found.collections} == {"ALPHA", "BETA"}
    assert all(entry.status == "available" for entry in found.items)
    assert _starts(transport, PAGES) == [0, 100, 200]


def _cut_by_error() -> tuple[list[Exchange], str]:
    return [status(search_url(PAGES, 100), 500)], search_url(PAGES, 100)


def _cut_by_malformed() -> tuple[list[Exchange], str]:
    bad = search_page(PAGES, 100, _pages(50, first=1100), total=150, override={"size": 49})
    return [bad], search_url(PAGES, 100)


@pytest.mark.parametrize("cut", [_cut_by_error, _cut_by_malformed])
async def test_discover_never_partial(cut: object) -> None:
    """A listing cut by an error or a malformed page raises; no later page is asked."""
    extra, last = cut()  # type: ignore[operator]
    site = _site(*_pages(150), blog("3001", "ALPHA"))
    transport = serve(site, *extra)
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert transport.urls_asked()[-1] == last


async def test_discover_never_partial_past_the_entry_bound() -> None:
    """100,001 entries raise rather than stop silently at 100,000."""
    total = 100_001
    served = []
    for start in range(0, total, 100):
        chunk = [{"id": str(start + n)} for n in range(min(100, total - start))]
        more = start + len(chunk) < total
        served.append(search_page(PAGES, start, chunk, total=total, more=more, times=1))
    transport = serve(_site(), *served)
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert transport.urls_asked()[-1] == search_url(PAGES, 100_000)


@pytest.mark.parametrize("code", [404, 410])
async def test_discover_never_partial_missing_space(code: int) -> None:
    """A configured space that answers 404 or 410 raises a config error, never an empty
    listing, and nothing after it is asked."""
    gone = status(api("space", "BETA"), code)
    transport = serve(basic_site(), gone)
    with pytest.raises(ConfluenceConfigError):
        await connector().discover(source(transport, "ALPHA", "BETA"))
    assert transport.urls_asked()[-1] == api("space", "BETA")


@pytest.mark.parametrize(
    "body",
    [
        space_body("BETA", status="archived"),
        space_body("BETA", type="personal"),
        space_body("OTHER"),
    ],
)
async def test_discover_refuses_other_spaces(body: Json) -> None:
    site = basic_site()
    site.spaces["BETA"] = body
    transport = serve(site)
    with pytest.raises(ConfluenceConfigError):
        await connector().discover(source(transport, "ALPHA", "BETA"))


async def test_bad_ids_are_skipped_with_reason() -> None:
    good = page("1001", "ALPHA")
    bad = [
        page("12a", "ALPHA"),
        page("123\n", "ALPHA"),
        page("\u0661\u0662\u0663", "ALPHA"),
        {**page("1004", "ALPHA"), "id": 1004},
        page("1005", "ALPHA", version={"number": 0}),
        page("1006", "ALPHA", version={"number": "3"}),
    ]
    att_bad = attachment("att12\n", good)
    att_link = attachment("att2002", good)
    att_link["_links"]["download"] = "/confluence/download/attachments/9999/x.txt"
    site = _site(good, *bad, att_bad, att_link)
    transport = serve(site)
    found = await connector().discover(source(transport, "ALPHA"))
    states = {e.ref.external_id: (e.status, e.reason) for e in found.items}
    assert states.pop("1001") == ("available", None)
    assert len(states) == 8
    for _ident, (state, reason) in states.items():
        assert state == "skipped"
        assert reason in SKIP_REASONS
    invalid = [i for i in states if i.startswith("invalid:")]
    assert len(invalid) == 5
    assert states["1005"][1] == states["1006"][1] == "invalid_version"
    assert states["att2002"][1] == "invalid_download"
    for asked in transport.urls_asked():
        assert "12a" not in asked
        assert "%0A" not in asked.upper()


def _restart_site(count: int = 150) -> FakeSite:
    return _site(*_pages(count))


def _fall(items: list[Json]) -> list[Exchange]:
    """A pass whose ``totalSize`` falls on its second page (fresh exchanges, served once)."""
    return [
        search_page(PAGES, 0, items[:100], total=150, more=True, times=1),
        search_page(PAGES, 100, items[100:149], total=149, times=1),
    ]


async def test_shifting_listing_restarts_then_raises() -> None:
    """A ``totalSize`` that falls restarts the listing once; a second fall raises."""
    items = _pages(150)
    transport = serve(_restart_site(), *_fall(items))
    found = await connector().discover(source(transport, "ALPHA"))
    assert sorted(_ids(found)) == sorted(str(c["id"]) for c in items)
    assert _starts(transport, PAGES) == [0, 100, 0, 100]
    transport = serve(_restart_site(), *_fall(items), *_fall(items))
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0, 100, 0, 100]


async def test_request_budget_covers_the_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 10,000-request bound is per listing, the one restart included (decision 14): it is
    lowered here so the restart's requests are counted against what the first pass spent."""
    from brain.connectors.confluence import listing

    items = _pages(150)
    monkeypatch.setattr(listing, "MAX_REQUESTS", 3)
    transport = serve(_restart_site(), *_fall(items))
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0, 100, 0]
    monkeypatch.setattr(listing, "MAX_REQUESTS", 4)
    transport = serve(_restart_site(), *_fall(items))
    found = await connector().discover(source(transport, "ALPHA"))
    assert sorted(_ids(found)) == sorted(str(c["id"]) for c in items)


async def test_missing_total_raises() -> None:
    items = _pages(10)
    transport = serve(_site(*items), search_page(PAGES, 0, items, total="absent"))
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0]


async def test_growing_listing_is_accepted() -> None:
    items = _pages(151)
    grow = [
        search_page(PAGES, 0, items[:100], total=150, more=True, times=1),
        search_page(PAGES, 100, items[100:], total=151, times=1),
    ]
    transport = serve(_site(*items), *grow)
    found = await connector().discover(source(transport, "ALPHA"))
    assert sorted(_ids(found)) == sorted(str(c["id"]) for c in items)
    assert _starts(transport, PAGES) == [0, 100]


def _duplicate(items: list[Json]) -> list[Exchange]:
    """A pass that repeats one id across the page boundary and leaves another out."""
    return [
        search_page(PAGES, 0, items[:100], total=150, more=True, times=1),
        search_page(PAGES, 100, items[99:149], total=150, times=1),
    ]


async def test_duplicate_id_is_not_a_full_count() -> None:
    items = _pages(150)
    transport = serve(_site(*items), *_duplicate(items))
    found = await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0, 100, 0, 100]
    assert sorted(_ids(found)) == sorted(str(c["id"]) for c in items)


async def test_one_restart_per_listing() -> None:
    """A fall of ``totalSize`` and then a short distinct count in the same listing raise: one
    restart in total, whichever rule triggers it."""
    items = _pages(150)
    transport = serve(_site(*items), *_fall(items), *_duplicate(items))
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0, 100, 0, 100]
    # the other order as well
    transport = serve(_site(*items), *_duplicate(items), *_fall(items))
    with pytest.raises(ConfluenceError):
        await connector().discover(source(transport, "ALPHA"))


def _odd_results() -> tuple[list[Json], list[Json], list[Json]]:
    """Pages, attachments and blog posts of ALPHA, some of them left out by the check."""
    root = page("1001", "ALPHA")
    trashed = page("1002", "ALPHA", status="trashed")
    other_space = page("1003", "BETA")
    other_type = blog("1004", "ALPHA")
    pages = [root, trashed, other_space, other_type, page("1005", "ALPHA", status="draft")]
    gone_container = attachment("att2002", trashed)
    absent = attachment("att2003", root)
    del absent["container"]
    elsewhere = attachment("att2004", root)
    elsewhere["container"]["space"] = {"key": "BETA"}
    blogpost = blog("1006", "ALPHA")
    not_page = attachment("att2005", root)
    not_page["container"]["type"] = "comment"
    atts = [attachment("att2001", root), gone_container, absent, elsewhere, not_page]
    return pages, atts, [blogpost, blog("1007", "ALPHA", status="historical")]


async def test_discover_checks_each_result() -> None:
    pages, atts, blogs = _odd_results()
    site = _site(*pages, *atts, *blogs)
    extra = [
        search_page(PAGES, 0, pages, total=5),
        search_page(discover_cql("ALPHA", "attachment"), 0, atts, total=5),
        search_page(discover_cql("ALPHA", "blogpost"), 0, blogs, total=2),
    ]
    transport = serve(site, *extra)
    found = await connector().discover(source(transport, "ALPHA"))
    assert sorted(_ids(found)) == ["1001", "1006", "att2001"]


async def test_count_covers_every_result_read() -> None:
    """A result from another space, an attachment of a trashed container and a malformed id
    count towards ``totalSize``: the listing ends cleanly, with no restart."""
    root = page("1001", "ALPHA")
    trashed = page("1002", "ALPHA", status="trashed")
    results = [root, page("1003", "BETA"), page("12x", "ALPHA")]
    atts = [attachment("att2001", root), attachment("att2002", trashed)]
    extra = [
        search_page(PAGES, 0, results[:2], total=3, more=True),
        search_page(PAGES, 2, results[2:], total=3),
        search_page(discover_cql("ALPHA", "attachment"), 0, atts, total=2),
    ]
    transport = serve(_site(root, trashed), *extra)
    found = await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport, PAGES) == [0, 2]
    assert _starts(transport, discover_cql("ALPHA", "attachment")) == [0]
    kept = {e.ref.external_id: e.status for e in found.items}
    assert kept["1001"] == kept["att2001"] == "available"
    assert len(kept) == 3


# changes ---------------------------------------------------------------------------------------

ALL = changes_cql(["ALPHA"])


def _changes_site(count: int) -> tuple[FakeSite, list[Json]]:
    items = _pages(count)
    return _site(*items), items


async def test_changes_first_pass_and_paging() -> None:
    site, items = _changes_site(150)
    transport = serve(site)
    given = source(transport, "ALPHA")
    checked = connector()
    first = await checked.changes(given, None)
    assert not first.complete
    assert [c.external_id for c in first.changes] == [str(c["id"]) for c in items[:100]]
    state = json.loads(first.next_checkpoint.value)
    assert state == {"since": None, "pass_start": NOW.isoformat(), "start": 100}
    second = await checked.changes(given, first.next_checkpoint)
    assert second.complete
    assert [c.external_id for c in second.changes] == [str(c["id"]) for c in items[100:]]
    assert _starts(transport, ALL) == [0, 100]
    assert "lastmodified%20%3E%3D" not in " ".join(transport.urls_asked())


async def test_next_since_overlaps_36_hours() -> None:
    """The completed pass's next ``since`` is the pass's start (not the end of the pass, not
    the newest ``lastmodified``) minus 36 hours."""
    site, items = _changes_site(150)
    for body in items:
        body["version"]["when"] = "2026-03-09T00:00:00.000Z"
    later = NOW + timedelta(hours=5)
    given = source(serve(site), "ALPHA")
    first = await connector(clock=lambda: NOW).changes(given, None)
    assert not first.complete
    second = await connector(clock=lambda: later).changes(given, first.next_checkpoint)
    assert second.complete
    since = items_policy.cql_date(NOW - timedelta(hours=36))
    assert since == "2026-02-28 00:00"
    state = json.loads(second.next_checkpoint.value)
    assert state == {"since": since, "pass_start": later.isoformat(), "start": 0}
    following = changes_cql(["ALPHA"], since)
    transport = serve(site, search_page(following, 0, items[:1]))
    third = await connector(clock=lambda: later).changes(
        source(transport, "ALPHA"), second.next_checkpoint
    )
    assert [c.external_id for c in third.changes] == ["1000"]
    assert transport.urls_asked() == [search_url(following, 0)]


async def test_replay_gives_same_keys() -> None:
    site, _items = _changes_site(3)
    given = source(serve(site), "ALPHA")
    one = await connector().changes(given, None)
    two = await connector().changes(given, None)
    assert [c.change_key for c in one.changes] == [c.change_key for c in two.changes]
    assert [c.change_key for c in one.changes] == ["1000:3", "1001:3", "1002:3"]
    newer = page("1000", "ALPHA", version={"number": 4})
    transport = serve(site, search_page(ALL, 0, [newer]))
    three = await connector().changes(source(transport, "ALPHA"), None)
    assert [c.change_key for c in three.changes] == ["1000:4"]
    assert [c.source_revision for c in three.changes] == ["4"]


async def test_collection_ids_agree_with_discover() -> None:
    site = basic_site()
    site.spaces["B2"] = space_body("B2")
    site.contents.append(page("7001", "B2"))
    given = source(serve(site), "ALPHA", "B2")
    found = await connector().discover(given)
    by_id = {e.ref.external_id: e.collection_id for e in found.items}
    batch = await connector().changes(given, None)
    assert batch.changes
    for change in batch.changes:
        assert change.collection_id == by_id[change.external_id]
    assert {c.external_id for c in found.collections} == {"ALPHA", "B2"}


async def test_unconfigured_space_left_out() -> None:
    root = page("1001", "ALPHA")
    results = [
        root,
        page("1002", "BETA"),
        page("1003", "ALPHA", status="trashed"),
        page("1004", "ALPHA", type="comment"),
        page("12a", "ALPHA"),
        attachment("att2001", page("1005", "ALPHA", status="trashed")),
        attachment("att2002", root),
    ]
    transport = serve(_site(root), search_page(ALL, 0, results))
    batch = await connector().changes(source(transport, "ALPHA"), None)
    assert [c.external_id for c in batch.changes] == ["1001", "att2002"]
    assert batch.complete


async def test_checkpoint_fields() -> None:
    site, _ = _changes_site(150)
    given = source(serve(site), "ALPHA")
    batch = await connector().changes(given, None)
    while True:
        value = batch.next_checkpoint.value
        assert len(value.encode()) <= MAX_CHECKPOINT_BYTES
        data = json.loads(value)
        assert set(data) == {"since", "pass_start", "start"}
        assert data["since"] is None or type(data["since"]) is str
        assert type(data["pass_start"]) is str
        assert type(data["start"]) is int
        assert data["start"] >= 0
        if batch.complete:
            break
        batch = await connector().changes(given, batch.next_checkpoint)


async def test_changing_total_does_not_stop_a_pass() -> None:
    items = _pages(150)
    served = [
        search_page(ALL, 0, items[:100], total=150, more=True),
        search_page(ALL, 100, items[100:], total=120),
    ]
    given = source(serve(_site(*items), *served), "ALPHA")
    first = await connector().changes(given, None)
    second = await connector().changes(given, first.next_checkpoint)
    assert second.complete
    served = [
        search_page(ALL, 0, items[:100], total=110, more=True),
        search_page(ALL, 100, items[100:], total=400),
    ]
    given = source(serve(_site(*items), *served), "ALPHA")
    first = await connector().changes(given, None)
    assert (await connector().changes(given, first.next_checkpoint)).complete


@pytest.mark.parametrize(
    "value",
    [
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":null,"start":0,"x":1}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":null}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":null,"start":"0"}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":5,"start":0}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":"yesterday","start":0}',
        '{"pass_start":"2026-03-01T12:00:00+01:00","since":null,"start":0}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":null,"start":-1}',
        '{"pass_start":"2026-03-01T12:00:00+00:00","since":null,"start":true}',
        "[]",
        "not json",
    ],
)
async def test_malformed_checkpoint_raises(value: str) -> None:
    transport = serve(_site())
    with pytest.raises(ConfluenceError):
        await connector().changes(source(transport, "ALPHA"), Checkpoint(value))
    assert transport.asked == []
