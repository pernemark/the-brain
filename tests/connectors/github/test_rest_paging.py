"""M05-2 criterion 5: pagination is all or nothing, and listings are never conditional."""

from __future__ import annotations

import inspect

import pytest

from brain.connectors.github import MAX_ENTRIES, MAX_PAGES, ApiError, GitHubClient, Listing
from brain.core.connector_api import ItemGone
from brain.testing.fake_fetch import Exchange

from .rest_support import API, answer, fixture, ok, recording_fetcher, rig

pytestmark = pytest.mark.anyio
COLLABORATORS = ("repositories", 1001, "collaborators")
ALL = (("affiliation", "all"),)
FIRST = f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100"
TEAMS = f"{API}/repositories/1001/teams?per_page=100"
BAD = ("X-Synthetic", "dropped\x01value")  # fails the layer's header rules: dropped and counted


def link(target: str, rel: str = "next") -> tuple[str, str]:
    return ("Link", f'<{target}>; rel="{rel}"')


def page_url(number: int) -> str:
    return TEAMS if number == 1 else f"{TEAMS}&page={number}"


def chain(pages: int, per_page: int = 1) -> list[Exchange]:
    found: list[Exchange] = []
    for number in range(1, pages + 1):
        entries = [{"id": number * 1000 + i} for i in range(per_page)]
        headers = (link(page_url(number + 1)),) if number < pages else ()
        found.append(ok(page_url(number), entries, headers))
    return found


def ids(listing: Listing) -> list[int]:
    assert type(listing.entries) is tuple
    return [entry["id"] for entry in listing.entries]


async def teams(built_exchanges: list[Exchange]) -> Listing:
    return await rig(built_exchanges).client.get_listing(("repositories", 1001, "teams"))


def test_get_listing_takes_no_etag() -> None:
    parameters = inspect.signature(GitHubClient.get_listing).parameters
    assert "etag" not in parameters
    assert set(parameters) == {"self", "path", "query", "items_key"}


async def test_three_pages_in_order_and_complete(monkeypatch: pytest.MonkeyPatch) -> None:
    exchanges = fixture("listing_three_pages.json")
    built = rig(exchanges)
    with recording_fetcher(monkeypatch) as recorded:
        listing = await built.client.get_listing(COLLABORATORS, ALL)
    assert listing.complete is True
    assert ids(listing) == [7, 8, 9, 30, 31]
    assert built.transport.urls_asked() == [exchange.url for exchange in exchanges]
    assert recorded.calls[0]["url"] == FIRST
    assert [call["url"] for call in recorded.calls[1:]] == [FIRST + "&page=2", FIRST + "&page=3"]
    built.transport.assert_all_used()


async def test_object_wrapped_listing() -> None:
    built = rig(fixture("listing_wrapped.json"))
    listing = await built.client.get_listing(
        ("installation", "repositories"), items_key="repositories"
    )
    assert listing.complete is True
    assert ids(listing) == [1001, 1002, 1003]
    built.transport.assert_all_used()


async def test_wrapped_listing_without_its_key_is_refused() -> None:
    built = rig([ok(f"{API}/installation/repositories?per_page=100", {"total_count": 0})])
    with pytest.raises(ApiError) as raised:
        await built.client.get_listing(("installation", "repositories"), items_key="repositories")
    assert raised.value.reason == "json"


async def test_no_listing_request_is_conditional(monkeypatch: pytest.MonkeyPatch) -> None:
    path = ("repositories", 1002, "collaborators")
    first = rig(fixture("collaborators_run1.json"))
    second = rig(fixture("collaborators_run2.json"))
    with recording_fetcher(monkeypatch) as recorded:
        before = await first.client.get_listing(path, ALL)
        after = await second.client.get_listing(path, ALL)
    assert ids(before) == [7, 8, 9, 30]
    assert ids(after) == [7, 8, 9]  # page 1 unchanged (same ETag), page 2 lost an entry
    assert before.complete is True
    assert after.complete is True
    assert len(recorded.calls) == 4
    for call in recorded.calls:
        assert all(name.lower() != "if-none-match" for name, _ in call["headers"])
    for hop in [*first.transport.sent, *second.transport.sent]:
        assert hop.header("If-None-Match") is None


async def test_304_on_a_listing_page_is_an_error() -> None:
    url = f"{API}/repositories/1002/collaborators?affiliation=all&per_page=100"
    built = rig([answer(url, 304, (("ETag", 'W/"synthetic-page-1"'),))])
    with pytest.raises(ApiError) as raised:
        await built.client.get_listing(("repositories", 1002, "collaborators"), ALL)
    assert raised.value.reason == "status"


async def test_dropped_header_without_link_is_incomplete() -> None:
    listing = await teams([ok(TEAMS, [{"id": 1}], (BAD,))])
    assert listing.complete is False
    assert ids(listing) == [1]


@pytest.mark.parametrize("rel", ["last", "prev", "first"])
async def test_dropped_header_with_link_without_next_is_incomplete(rel: str) -> None:
    headers = (link(TEAMS + "&page=1", rel),)
    assert (await teams([ok(TEAMS, [{"id": 1}], (*headers, BAD))])).complete is False
    assert (await teams([ok(TEAMS, [{"id": 1}], headers)])).complete is True


async def test_last_page_without_link_is_complete() -> None:
    listing = await teams([ok(TEAMS, [])])
    assert listing.complete is True
    assert listing.entries == ()


async def test_next_to_another_origin_is_incomplete() -> None:
    for elsewhere in (
        "https://other.test/repositories/1001/teams?page=2",
        "https://api.github.com:8443/repositories/1001/teams?page=2",
        "http://api.github.com/repositories/1001/teams?page=2",
        "https://api.github.com/../teams?page=2",
        "https://api.github.com/repositories/1001/teams%2F..?page=2",
    ):
        built = rig([ok(TEAMS, [{"id": 1}], (link(elsewhere),))])
        listing = await built.client.get_listing(("repositories", 1001, "teams"))
        assert listing.complete is False
        assert ids(listing) == [1]
        assert built.transport.urls_asked() == [TEAMS]


async def test_repeated_next_is_incomplete() -> None:
    second = page_url(2)
    exchanges = [
        ok(TEAMS, [{"id": 1}], (link(second),)),
        ok(second, [{"id": 2}], (link(TEAMS),)),
    ]
    built = rig(exchanges)
    listing = await built.client.get_listing(("repositories", 1001, "teams"))
    assert listing.complete is False
    assert ids(listing) == [1, 2]
    assert built.transport.urls_asked() == [TEAMS, second]


async def test_unreadable_link_is_incomplete() -> None:
    for value in (
        f"{page_url(2)}; rel=next",
        f'<{page_url(2)}> rel="next"',
        f'<{page_url(2)}>; rel="next",',
    ):
        listing = await teams([ok(TEAMS, [{"id": 1}], (("Link", value),))])
        assert listing.complete is False, value


@pytest.mark.parametrize(
    "params",
    [
        'rel="next"; rel="prev"',
        'rel="prev"; rel="next"',
        "rel=next; REL=prev",
        'Rel="prev"; rel="next"',
        'rel="next"; rel="next"',
    ],
)
async def test_entry_with_two_rel_parameters_is_incomplete(params: str) -> None:
    # Whichever ``rel`` would win, a ``prev`` must never hide a ``next``: the links are unreadable.
    headers = (("Link", f"<{page_url(2)}>; {params}"),)
    listing = await teams([ok(TEAMS, [{"id": 1}], headers), ok(page_url(2), [{"id": 2}])])
    assert listing.complete is False
    assert ids(listing) == [1]


async def test_two_next_targets_are_incomplete() -> None:
    headers = (link(page_url(2)), link(page_url(3)))
    assert (await teams([ok(TEAMS, [{"id": 1}], headers)])).complete is False


async def test_next_among_several_link_lines_is_followed() -> None:
    headers = (link(page_url(9), "last"), ("Link", f'<{page_url(2)}>; rel="prev next"'))
    listing = await teams([ok(TEAMS, [{"id": 1}], headers), ok(page_url(2), [{"id": 2}])])
    assert listing.complete is True
    assert ids(listing) == [1, 2]


async def test_page_bound() -> None:
    complete = await teams(chain(MAX_PAGES))
    assert complete.complete is True
    assert len(ids(complete)) == MAX_PAGES
    exchanges = chain(MAX_PAGES + 1)
    built = rig(exchanges)
    listing = await built.client.get_listing(("repositories", 1001, "teams"))
    assert listing.complete is False
    assert len(ids(listing)) == MAX_PAGES
    assert page_url(MAX_PAGES + 1) not in built.transport.urls_asked()


async def test_entry_bound() -> None:
    full = [{"id": i} for i in range(1, MAX_ENTRIES + 1)]
    exact = await teams([ok(TEAMS, full, (link(page_url(2)),)), ok(page_url(2), [])])
    assert exact.complete is True
    assert len(ids(exact)) == MAX_ENTRIES
    over = await teams([ok(TEAMS, full, (link(page_url(2)),)), ok(page_url(2), [{"id": 0}])])
    assert over.complete is False
    assert len(ids(over)) == MAX_ENTRIES
    assert ids(over)[-1] == MAX_ENTRIES


async def test_error_on_a_later_page_raises() -> None:
    second = page_url(2)
    built = rig(
        [
            ok(TEAMS, [{"id": 1}], (link(second),)),
            answer(second, 500),
            answer(second, 404),
        ]
    )
    with pytest.raises(ItemGone):
        await built.client.get_listing(("repositories", 1001, "teams"))
    assert built.clock.sleeps == [1]


@pytest.mark.parametrize("entry", [1, "x", None, [], True, 1.5])
async def test_non_object_entry_is_refused(entry: object) -> None:
    built = rig([ok(TEAMS, [{"id": 1}, entry])])
    with pytest.raises(ApiError) as raised:
        await built.client.get_listing(("repositories", 1001, "teams"))
    assert raised.value.reason == "json"


@pytest.mark.parametrize("page", [{"id": 1}, "x", None, 3])
async def test_non_list_page_is_refused(page: object) -> None:
    built = rig([ok(TEAMS, page)])
    with pytest.raises(ApiError) as raised:
        await built.client.get_listing(("repositories", 1001, "teams"))
    assert raised.value.reason == "json"


async def test_caller_query_comes_first_and_per_page_is_added() -> None:
    url = f"{API}/orgs/synthetic-org/teams?page=1&per_page=100"
    built = rig([ok(url, [])])
    await built.client.get_listing(("orgs", "synthetic-org", "teams"), (("page", 1),))
    assert built.transport.urls_asked() == [url]
