"""M05-8 criterion 3: an incomplete or unreadable thread listing never shrinks the item set
(decision 2; spec D5). ``discover`` and ``changes`` raise and return nothing, so reconcile deletes
nothing and the checkpoint does not move. Synthetic values only."""

from __future__ import annotations

from typing import Any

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
    answer,
    issues_url,
    link,
    ok,
    org_exchanges,
    pulls_url,
    run,
    stub_connector,
    stub_source,
)
from tests.connectors.github.thread_support import (
    ALPHA,
    issue,
    no_git,
    pull,
    repo,
    thread_stub,
)

pytestmark = pytest.mark.anyio
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))
KINDS = ["issues", "pulls"]


def _url(kind: str, page: int = 1) -> str:
    return issues_url(ALPHA, page=page) if kind == "issues" else pulls_url(ALPHA, page=page)


def _entries(kind: str, start: int) -> list[dict[str, Any]]:
    return [issue(start), issue(start + 1)] if kind == "issues" else [pull(start)]


def _before(kind: str) -> list[Exchange]:
    """The organisation, the repository listing (``has_issues`` true) and, for the pulls case, a
    complete issues listing."""
    found = org_exchanges([no_git(repo(ALPHA, has_issues=True))])
    if kind == "pulls":
        found.append(ok(issues_url(ALPHA), [issue(1)]))
    return found


def _paged(kind: str, page2: Exchange) -> list[Exchange]:
    first = ok(_url(kind), _entries(kind, 10), (link(_url(kind, 2)),))
    return [*_before(kind), first, page2]


CASES: dict[str, Any] = {
    "dropped-no-link": lambda kind: (BAD,),
    "dropped-link-without-next": lambda kind: (link(_url(kind), "last"), BAD),
    "two-rel": lambda kind: (("Link", f'<{_url(kind, 3)}>; rel="next"; rel="last"'),),
    "two-next": lambda kind: (
        ("Link", f'<{_url(kind, 3)}>; rel="next", <{_url(kind, 4)}>; rel="next"'),
    ),
    "other-origin": lambda kind: (
        link(_url(kind, 3).replace("https://api.github.com", "https://other.test")),
    ),
    "repeated": lambda kind: (link(_url(kind)),),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("case", list(CASES))
async def test_incomplete_raises(kind: str, case: str) -> None:
    def exchanges() -> list[Exchange]:
        headers = CASES[case](kind)
        return _paged(kind, ok(_url(kind, 2), _entries(kind, 20), headers))

    built = run(exchanges())
    with pytest.raises(ListingIncomplete) as raised:
        await built.connector.discover(built.source)
    assert raised.value.__context__ is None
    again = run(exchanges())
    with pytest.raises(ListingIncomplete):
        await again.connector.changes(again.source, None)
    assert again.urls()[-2:] == [_url(kind), _url(kind, 2)]


@pytest.mark.parametrize("kind", KINDS)
async def test_incomplete_raises_page_1002(kind: str) -> None:
    """The client stops at page 1002 with ``complete=False`` (stub client)."""
    many = tuple(issue(n) for n in range(1, 50))
    pulls = tuple(pull(n) for n in range(100, 150))
    stub = thread_stub([no_git(repo(ALPHA))], {ALPHA: (many, pulls)})
    resource = "issues" if kind == "issues" else "pulls"
    read = stub.listings[("repositories", ALPHA, resource)]
    stub.listings[("repositories", ALPHA, resource)] = Listing(read.entries, False)
    with pytest.raises(ListingIncomplete):
        await stub_connector(stub).discover(stub_source())
    with pytest.raises(ListingIncomplete):
        await stub_connector(stub).changes(stub_source(), None)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("headers", [(), DROPPED_LIMIT], ids=["plain", "limit-dropped"])
@pytest.mark.parametrize("page", [1, 2])
async def test_denied_is_unavailable(
    kind: str, headers: tuple[tuple[str, str], ...], page: int
) -> None:
    def exchanges() -> list[Exchange]:
        if page == 1:
            return [*_before(kind), answer(_url(kind), 403, headers)]
        return _paged(kind, answer(_url(kind, 2), 403, headers))

    built = run(exchanges())
    with pytest.raises(ListingUnavailable) as raised:
        await built.connector.discover(built.source)
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    again = run(exchanges())
    with pytest.raises(ListingUnavailable):
        await again.connector.changes(again.source, None)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("status", [404, 410])
async def test_gone_is_unavailable(kind: str, status: int) -> None:
    built = run([*_before(kind), answer(_url(kind), status)])
    with pytest.raises(ListingUnavailable):
        await built.connector.discover(built.source)
    again = run([*_before(kind), answer(_url(kind), status)])
    with pytest.raises(ListingUnavailable):
        await again.connector.changes(again.source, None)


@pytest.mark.parametrize("kind", KINDS)
async def test_operational_errors_propagate(kind: str) -> None:
    reset = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))
    limited = run([*_before(kind), answer(_url(kind), 403, reset)])
    with pytest.raises(RateLimited):
        await limited.connector.discover(limited.source)
    limited = run([*_before(kind), answer(_url(kind), 429, (("Retry-After", "3600"),))])
    with pytest.raises(RateLimited):
        await limited.connector.changes(limited.source, None)
    down = run([*_before(kind), answer(_url(kind), 503, times=3)])
    with pytest.raises(ApiUnavailable):
        await down.connector.discover(down.source)
    assert down.clock.sleeps == [1, 4]
