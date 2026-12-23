"""M05-3 criterion 2: the inventory, read by login with the organisation's id checked (decisions 3
and 4). Synthetic fixtures over the replay transport; stub clients for the large bounds."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import (
    MAX_REPOSITORIES,
    Listing,
    ListingIncomplete,
    ListingInvalid,
    ScopeMismatch,
)
from brain.core.connector_api import DiscoveredItem, ItemRef
from tests.connectors.github.sync_support import (
    ORG,
    ORG2,
    ORG2_ID,
    ORG_ID,
    TWO_ORGS,
    StubClient,
    collaborator,
    collaborators_url,
    config,
    entries,
    fixture,
    ok,
    org_exchanges,
    org_object,
    org_url,
    record,
    ref,
    repo_team,
    repo_url,
    repos_url,
    run,
    stub_connector,
    stub_source,
    teams_url,
    tree_team,
    tree_url,
    without_git,
)

pytestmark = pytest.mark.anyio


def ids(items: Any) -> list[str]:
    """The repository items' ids (M05-4 lists a ``repo/<id>/tree`` marker beside each disabled
    repository; the repositories here are listed disabled, so none is synced)."""
    return [item.ref.external_id for item in repositories(items)]


def repositories(items: Any) -> list[Any]:
    return [item for item in items if item.ref.external_id.count("/") == 1]


async def test_two_organisations_in_order() -> None:
    built = run(without_git(fixture("two_organisations.json")), settings=config(orgs=TWO_ORGS))
    found = await built.connector.discover(built.source)
    assert ids(found.items) == ["repo/1001", "repo/1002", "repo/1003", "repo/2001"]
    assert [c.external_id for c in found.collections] == ids(found.items)
    assert [item.path for item in repositories(found.items)] == [
        "synthetic-org/synthetic-repo-1001",
        "synthetic-org/synthetic-repo-1002",
        "synthetic-org/synthetic-repo-1003",
        "synthetic-org-2/synthetic-repo-2001",
    ]
    built.transport.assert_all_used()


async def test_requests_by_login_with_id_check() -> None:
    built = run(without_git(fixture("two_organisations.json")), settings=config(orgs=TWO_ORGS))
    await built.connector.discover(built.source)
    assert built.urls() == [
        "https://api.github.com/orgs/synthetic-org",
        "https://api.github.com/orgs/synthetic-org/repos?type=all&sort=created&direction=asc&per_page=100",
        "https://api.github.com/orgs/synthetic-org/repos?type=all&sort=created&direction=asc&per_page=100&page=2",
        "https://api.github.com/orgs/synthetic-org-2",
        "https://api.github.com/orgs/synthetic-org-2/repos?type=all&sort=created&direction=asc&per_page=100",
    ]


async def test_org_id_mismatch() -> None:
    built = run([ok(org_url(), org_object(ORG, 501))])
    with pytest.raises(ScopeMismatch):
        await built.connector.discover(built.source)
    assert built.urls() == [org_url()]  # no repository request follows
    again = run([ok(org_url(), org_object(ORG, 501))])
    with pytest.raises(ScopeMismatch):
        await again.connector.changes(again.source, None)
    assert again.urls() == [org_url()]


@pytest.mark.parametrize(
    "answer",
    [
        org_object() | {"type": "User"},
        org_object() | {"type": None},
        org_object() | {"id": True},
        {"login": ORG},
        [org_object()],
    ],
    ids=["user", "type-null", "id-bool", "no-id", "not-object"],
)
async def test_org_type_not_organization(answer: Any) -> None:
    built = run([ok(org_url(), answer)])
    with pytest.raises(ScopeMismatch):
        await built.connector.discover(built.source)
    assert built.urls() == [org_url()]


async def test_entry_of_other_owner() -> None:
    built = run(org_exchanges([record(1001), record(1002, owner_id=ORG2_ID)]))
    with pytest.raises(ScopeMismatch):
        await built.connector.discover(built.source)


def _without(key: str) -> dict[str, Any]:
    value = record(1001)
    del value[key]
    return value


@pytest.mark.parametrize(
    "entry",
    [
        _without("id"),
        record(1001) | {"id": True},
        record(1001) | {"id": "7"},
        record(1001) | {"id": 0},
        record(1001) | {"id": 2**63},
        _without("owner"),
        record(1001) | {"owner": "synthetic-org"},
        record(1001) | {"owner": {"login": ORG}},
        record(1001) | {"owner": {"id": True}},
        "repo",
    ],
    ids=[
        "missing",
        "true",
        "str",
        "zero",
        "2-63",
        "no-owner",
        "owner-str",
        "owner-no-id",
        "owner-id-bool",
        "not-object",
    ],
)
async def test_entry_without_valid_id(entry: Any) -> None:
    stub = StubClient(
        {("orgs", ORG): org_object()},
        {("orgs", ORG, "repos"): Listing((record(1000), entry), True)},
    )
    with pytest.raises(ListingInvalid):
        await stub_connector(stub).discover(stub_source())
    with pytest.raises(ListingInvalid):
        await stub_connector(stub).changes(stub_source(), None)


async def test_entry_without_id_over_the_wire() -> None:
    built = run(org_exchanges([record(1000), _without("id")]))
    with pytest.raises(ListingInvalid):
        await built.connector.discover(built.source)


async def test_duplicate_id_keeps_last() -> None:
    first = record(1001, "synthetic-old", disabled=True)
    listed = [first, record(1002, disabled=True), record(1001, "synthetic-new", disabled=True)]
    built = run(org_exchanges(listed))
    found = await built.connector.discover(built.source)
    assert ids(found.items) == ["repo/1001", "repo/1002"]
    assert found.items[0].path == "synthetic-org/synthetic-new"


async def test_repository_under_two_organisations_keeps_last() -> None:
    """A repository transferred between the two reads: the last organisation's entry wins."""
    exchanges = [
        *org_exchanges([record(1001, "synthetic-old", disabled=True)]),
        *org_exchanges(
            [record(1001, "synthetic-moved", owner=ORG2, owner_id=ORG2_ID, disabled=True)],
            ORG2,
            ORG2_ID,
        ),
    ]
    built = run(exchanges, settings=config(orgs=TWO_ORGS))
    found = await built.connector.discover(built.source)
    assert ids(found.items) == ["repo/1001"]
    assert found.items[0].path == "synthetic-org-2/synthetic-moved"


def _stub(*counts: int, complete: bool = True) -> StubClient:
    objects: dict[tuple[Any, ...], Any] = {}
    listings: dict[tuple[Any, ...], Listing] = {}
    start = 1
    for number, count in enumerate(counts):
        login, org_id = (ORG, ORG_ID) if number == 0 else (ORG2, ORG2_ID)
        objects[("orgs", login)] = org_object(login, org_id)
        listings[("orgs", login, "repos")] = Listing(
            entries(start, count, org_id, disabled=True), complete
        )
        start += count
    return StubClient(objects, listings)


async def test_bound() -> None:
    at_bound = _stub(MAX_REPOSITORIES)
    found = await stub_connector(at_bound).discover(stub_source())
    assert len(repositories(found.items)) == MAX_REPOSITORIES
    with pytest.raises(ListingIncomplete):
        await stub_connector(_stub(MAX_REPOSITORIES // 2, MAX_REPOSITORIES // 2 + 1)).discover(
            stub_source(config(orgs=TWO_ORGS))
        )


async def test_entry_100_001_is_incomplete() -> None:
    """The item cap: a listing of 100 001 entries, whether marked complete or as the client
    returns it at entry 100 001 (the first 100 000 and ``complete=False``)."""
    with pytest.raises(ListingIncomplete):
        await stub_connector(_stub(MAX_REPOSITORIES + 1)).discover(stub_source())
    with pytest.raises(ListingIncomplete):
        await stub_connector(_stub(MAX_REPOSITORIES, complete=False)).changes(stub_source(), None)


async def test_no_name_in_any_request() -> None:
    name = ".github"
    value = record(1001, name)
    exchanges = [
        *org_exchanges([value | {"disabled": True}]),  # no Git part (M05-4)
        ok(repo_url(1001), value),
        ok(repo_url(1001), value),
        ok(collaborators_url(1001), [collaborator(7)]),
        ok(teams_url(1001), [repo_team(10)]),
        ok(org_url(), org_object()),
        ok(tree_url(), [tree_team(10)]),
    ]
    built = run(exchanges)
    found = await built.connector.discover(built.source)
    assert found.items[0] == DiscoveredItem(
        ItemRef("repo/1001", "synthetic-org/.github", found.items[0].ref.source_revision),
        "repo/1001",
        "available",
    )
    fetched = await built.connector.fetch(built.source, ItemRef("repo/1001"))
    assert fetched.canonical_url == "https://github.com/synthetic-org/.github"
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert evidence.principal_strings() == ["github:team/github.com/10", "github:user/github.com/7"]
    built.transport.assert_all_used()
    for url in built.urls():
        path = url.removeprefix("https://api.github.com")
        assert name not in path
        assert "synthetic-repo" not in path
    assert repos_url() in built.urls()
