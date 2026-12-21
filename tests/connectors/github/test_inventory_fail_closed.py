"""M05-3 criterion 3: an incomplete or unreadable listing never shrinks the inventory (decision 4,
spec D5). ``discover`` and ``changes`` raise and return nothing, so reconcile deletes nothing."""

from __future__ import annotations

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    Listing,
    ListingIncomplete,
    ListingUnavailable,
    RateLimited,
)
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import NOW
from tests.connectors.github.sync_support import (
    BAD,
    ORG,
    StubClient,
    answer,
    entries,
    link,
    ok,
    org_object,
    org_url,
    record,
    repos_url,
    run,
    stub_connector,
    stub_source,
)

pytestmark = pytest.mark.anyio
# A 403 whose rate-limit headers the layer dropped (control characters fail its header rules).
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))
PAGE2 = repos_url(page=2)
PAGE3 = repos_url(page=3)


def _page2(headers: tuple[tuple[str, str], ...]) -> list[Exchange]:
    return [
        ok(org_url(), org_object()),
        ok(repos_url(), [record(1001), record(1002)], (link(PAGE2),)),
        ok(PAGE2, [record(1003)], headers),
    ]


CASES: dict[str, tuple[tuple[str, str], ...]] = {
    "dropped-no-link": (BAD,),
    "dropped-link-without-next": (link(repos_url(page=1), "last"), BAD),
    "two-rel": (("Link", f'<{PAGE3}>; rel="next"; rel="last"'),),
    "two-next": (("Link", f'<{PAGE3}>; rel="next", <{repos_url(page=4)}>; rel="next"'),),
    "other-origin": (link(PAGE3.replace("https://api.github.com", "https://other.test")),),
    "repeated": (link(repos_url()),),
}


@pytest.mark.parametrize("headers", CASES.values(), ids=CASES.keys())
async def test_incomplete_raises(headers: tuple[tuple[str, str], ...]) -> None:
    built = run(_page2(headers))
    with pytest.raises(ListingIncomplete):
        await built.connector.discover(built.source)
    again = run(_page2(headers))
    with pytest.raises(ListingIncomplete):
        await again.connector.changes(again.source, None)
    assert again.urls() == [org_url(), repos_url(), PAGE2]


async def test_incomplete_raises_page_1002() -> None:
    """The client stops at page 1002 with ``complete=False`` (stub client)."""
    stub = StubClient(
        {("orgs", ORG): org_object()},
        {("orgs", ORG, "repos"): Listing(entries(1, 1001 * 100), False)},
    )
    with pytest.raises(ListingIncomplete):
        await stub_connector(stub).discover(stub_source())
    with pytest.raises(ListingIncomplete):
        await stub_connector(stub).changes(stub_source(), None)


@pytest.mark.parametrize("headers", [(), DROPPED_LIMIT], ids=["plain", "limit-dropped"])
async def test_denied_is_unavailable(headers: tuple[tuple[str, str], ...]) -> None:
    on_org = run([answer(org_url(), 403, headers)])
    with pytest.raises(ListingUnavailable) as raised:
        await on_org.connector.discover(on_org.source)
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None

    def on_page2() -> list[Exchange]:
        return [
            ok(org_url(), org_object()),
            ok(repos_url(), [record(1001)], (link(PAGE2),)),
            answer(PAGE2, 403, headers),
        ]

    built = run(on_page2())
    with pytest.raises(ListingUnavailable):
        await built.connector.discover(built.source)
    built = run(on_page2())
    with pytest.raises(ListingUnavailable):
        await built.connector.changes(built.source, None)
    assert built.urls() == [org_url(), repos_url(), PAGE2]


@pytest.mark.parametrize("status", [404, 410])
async def test_gone_is_unavailable(status: int) -> None:
    built = run([answer(org_url(), status)])
    with pytest.raises(ListingUnavailable):
        await built.connector.discover(built.source)
    listing_gone = run([ok(org_url(), org_object()), answer(repos_url(), status)])
    with pytest.raises(ListingUnavailable):
        await listing_gone.connector.changes(listing_gone.source, None)


async def test_operational_errors_propagate() -> None:
    reset = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))
    limited = run([answer(org_url(), 403, reset)])
    with pytest.raises(RateLimited):
        await limited.connector.discover(limited.source)
    limited = run(
        [ok(org_url(), org_object()), answer(repos_url(), 429, (("Retry-After", "3600"),))]
    )
    with pytest.raises(RateLimited):
        await limited.connector.changes(limited.source, None)
    down = run([ok(org_url(), org_object()), answer(repos_url(), 503, times=3)])
    with pytest.raises(ApiUnavailable):
        await down.connector.discover(down.source)
    assert down.clock.sleeps == [1, 4]
