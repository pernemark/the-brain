"""M05-3 criterion 8: incomplete permission listings and 304s never give evidence (decision 9,
spec D5), and nothing is kept between calls (D13)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from brain.connectors.github import Listing, TeamTree, evidence_reads
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.evidence_policy import repository_evidence
from brain.core.connector_api import PUBLIC, PermissionUnknown
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.sync_support import (
    BAD,
    ORG,
    StubClient,
    collaborator,
    collaborators_url,
    inherited,
    link,
    ok,
    org_exchanges,
    org_object,
    org_url,
    record,
    ref,
    repo_team,
    repo_url,
    run,
    stub_connector,
    stub_source,
    teams_url,
    tree_team,
    tree_url,
)

pytestmark = pytest.mark.anyio
TREE = [tree_team(1), tree_team(10, 1), tree_team(11, 10), tree_team(20)]
ETAG = (("ETag", '"synthetic-etag-7"'),)

URLS: dict[str, Callable[..., str]] = {
    "collaborators": collaborators_url,
    "teams": teams_url,
    "tree": lambda _id, page=1: tree_url(page=page),
}


def _paged(where: str, headers: tuple[tuple[str, str], ...]) -> list[Exchange]:
    """A private repository whose ``where`` listing has a complete page 1 and a bad page 2."""
    first: dict[str, list[dict[str, Any]]] = {
        "collaborators": [collaborator(7)],
        "teams": [repo_team(10)],
        "tree": TREE[:2],
    }
    found = [ok(repo_url(1001), record(1001))]
    for name in ("collaborators", "teams", "tree"):
        page = URLS[name]
        if name == "tree":
            found.append(ok(org_url(), org_object()))
        if name != where:
            found.append(ok(page(1001), first[name] if name != "tree" else TREE))
            continue
        rest = TREE[2:] if name == "tree" else first[name]
        found.append(ok(page(1001), first[name], (link(page(1001, page=2)),)))
        found.append(ok(page(1001, page=2), rest, headers))
    if where == "collaborators":  # the other two are whole, so both are read again (M05-24)
        found += [ok(tree_url(), TREE), ok(teams_url(1001), first["teams"])]
    return found


def _page3(where: str) -> str:
    return URLS[where](1001, page=3)


CASES: dict[str, Any] = {
    "dropped-no-link": lambda where: (BAD,),
    "dropped-link-without-next": lambda where: (link(URLS[where](1001), "last"), BAD),
    "two-rel": lambda where: (("Link", f'<{_page3(where)}>; rel="next"; rel="last"'),),
    "two-next": lambda where: (
        ("Link", f'<{_page3(where)}>; rel="next", <{URLS[where](1001, page=4)}>; rel="next"'),
    ),
    "other-origin": lambda where: (
        link(_page3(where).replace("https://api.github.com", "https://other.test")),
    ),
    "repeated": lambda where: (link(URLS[where](1001)),),
}


@pytest.mark.parametrize("where", ["collaborators", "teams", "tree"])
@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
async def test_incomplete_listing_unknown(where: str, case: Any) -> None:
    built = run(_paged(where, case(where)))
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref(1001, built))
    assert str(raised.value) == fail.LISTING
    assert URLS[where](1001, page=2) in built.urls()


@pytest.mark.parametrize("where", ["collaborators", "teams", "tree"])
async def test_incomplete_listing_unknown_page_1002(where: str) -> None:
    """The client's answer after page 1001: the entries read so far and ``complete=False``."""
    listings = {
        ("repositories", 1001, "collaborators"): Listing((collaborator(7),), True),
        ("repositories", 1001, "teams"): Listing((repo_team(10),), True),
        ("orgs", ORG, "teams"): Listing(tuple(TREE), True),
    }
    key = {
        "collaborators": ("repositories", 1001, "collaborators"),
        "teams": ("repositories", 1001, "teams"),
        "tree": ("orgs", ORG, "teams"),
    }[where]
    listings[key] = Listing(listings[key].entries, False)
    objects = {("repositories", 1001): record(1001), ("orgs", ORG): org_object()}
    stub = StubClient(objects, listings)
    with pytest.raises(PermissionUnknown) as raised:
        await stub_connector(stub).permissions(stub_source(), ref(1001, stub))
    assert str(raised.value) == fail.LISTING


async def test_listings_passed_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    given: dict[str, Any] = {}
    original = repository_evidence

    def spy(**kwargs: Any) -> Any:
        given.update(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(evidence_reads, "repository_evidence", spy)
    collaborators = Listing((collaborator(7),), True)
    teams = Listing((repo_team(10),), True)
    tree = Listing(tuple(TREE), True)
    stub = StubClient(
        {("repositories", 1001): record(1001), ("orgs", ORG): org_object()},
        {
            ("repositories", 1001, "collaborators"): collaborators,
            ("repositories", 1001, "teams"): teams,
            ("orgs", ORG, "teams"): tree,
        },
    )
    await stub_connector(stub).permissions(stub_source(), ref(1001, stub))
    assert given["collaborators"] is collaborators
    assert given["teams"] is teams
    assert type(given["team_tree"]) is TeamTree
    assert given["team_tree"].listing is tree
    assert given["team_tree"].org_id == 500


def _state(
    value: dict[str, Any],
    collaborators: list[list[dict[str, Any]]],
    teams: list[dict[str, Any]],
    tree: list[dict[str, Any]] = TREE,
    etag: tuple[tuple[str, str], ...] = (),
) -> list[Exchange]:
    found = [ok(repo_url(1001), value, etag)]
    if value.get("visibility") == "public" or value.get("disabled") is True:
        return found
    pages = len(collaborators)
    for number, entries in enumerate(collaborators, start=1):
        headers = etag + (
            (link(collaborators_url(1001, page=number + 1)),) if number < pages else ()
        )
        found.append(ok(collaborators_url(1001, page=number), entries, headers))
    found.append(ok(teams_url(1001), teams, etag))
    if teams:
        found += [ok(org_url(), org_object(), etag), ok(tree_url(), tree, etag)]
        if inherited(teams, tree):  # read twice (M05-24 decision 7)
            found += [ok(tree_url(), tree, etag), ok(teams_url(1001), teams, etag)]
    return found


async def test_no_conditional_requests() -> None:
    state = _state(record(1001), [[collaborator(7)]], [repo_team(10)], etag=ETAG)
    exchanges = [
        *state,
        *_state(record(1001), [[collaborator(7)]], [repo_team(10)], etag=ETAG),
        ok(repo_url(1001), record(1001), ETAG),
        ok(repo_url(1001), record(1001), ETAG),
        # Listed disabled: no Git part (M05-4), so these four calls make only these requests.
        *org_exchanges([record(1001, disabled=True)]),
        *org_exchanges([record(1001, disabled=True)]),
        *org_exchanges([record(1001, disabled=True)]),
        *org_exchanges([record(1001, disabled=True)]),
    ]
    for exchange in exchanges:
        exchange.headers = exchange.headers + (ETAG if ETAG[0] not in exchange.headers else ())
    built = run(exchanges)
    connector, source = built.connector, built.source
    for _ in range(2):
        await connector.permissions(source, ref(1001, built))
    for _ in range(2):
        await connector.fetch(source, ref(1001))
    for _ in range(2):
        await connector.discover(source)
    for _ in range(2):
        await connector.changes(source, None)
    built.transport.assert_all_used()
    assert len(built.transport.sent) == len(exchanges)
    for hop in built.transport.sent:
        assert hop.header("If-None-Match") is None


async def test_no_cache_between_calls() -> None:
    first = _state(record(1001), [[collaborator(7), collaborator(8)]], [], etag=ETAG)
    second = _state(record(1001), [[collaborator(7)]], [], etag=ETAG)
    built = run([*first, *second])
    one = await built.connector.permissions(built.source, ref(1001, built))
    two = await built.connector.permissions(built.source, ref(1001, built))
    assert "github:user/github.com/8" in one.principal_strings()
    assert "github:user/github.com/8" not in two.principal_strings()
    assert two.read_at > one.read_at
    assert built.ticks.log == [0, len(first)]
    assert built.urls() == [exchange.url for exchange in [*first, *second]]
    built.transport.assert_all_used()


def _moved_tree() -> list[dict[str, Any]]:
    return [tree_team(1), tree_team(10, 1), tree_team(11, 20), tree_team(20)]


REVOKED: dict[str, tuple[list[Exchange], list[Exchange], str]] = {
    "collaborator-page-2": (
        _state(record(1001), [[collaborator(7)], [collaborator(8)]], []),
        _state(record(1001), [[collaborator(7)], []], []),
        "github:user/github.com/8",
    ),
    "team-removed": (
        _state(record(1001), [[]], [repo_team(10)]),
        _state(record(1001), [[]], []),
        "github:team/github.com/10",
    ),
    "child-team-moved": (
        _state(record(1001), [[]], [repo_team(10), repo_team(20, pull=False)]),
        _state(record(1001), [[]], [repo_team(10), repo_team(20, pull=False)], _moved_tree()),
        "github:team/github.com/11",
    ),
    "pull-false": (
        _state(record(1001), [[collaborator(7)]], []),
        _state(record(1001), [[collaborator(7, pull=False)]], []),
        "github:user/github.com/7",
    ),
    "internal-to-private": (
        _state(record(1001, visibility="internal"), [[collaborator(7)]], []),
        _state(record(1001), [[collaborator(7)]], []),
        "github:org-members/github.com/500",
    ),
    "public-to-private": (
        _state(record(1001, visibility="public"), [], []),
        _state(record(1001), [[collaborator(7)]], []),
        PUBLIC,
    ),
    "disabled": (
        _state(record(1001), [[collaborator(7)]], []),
        _state(record(1001, disabled=True), [], []),
        "github:user/github.com/7",
    ),
}


@pytest.mark.parametrize(("first", "second", "principal"), REVOKED.values(), ids=REVOKED.keys())
async def test_revoked_between_calls(
    first: list[Exchange], second: list[Exchange], principal: str
) -> None:
    built = run([*first, *second])
    one = await built.connector.permissions(built.source, ref(1001, built))
    two = await built.connector.permissions(built.source, ref(1001, built))
    assert principal in one.principal_strings()
    assert principal not in two.principal_strings()
    built.transport.assert_all_used()
