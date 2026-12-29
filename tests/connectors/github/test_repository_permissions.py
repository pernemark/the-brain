"""M05-3 criterion 7: ``permissions()`` and ``repository_permissions`` (decision 9)."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    GitHubClient,
    RateLimited,
    repository_permissions,
)
from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.rest_values import NotModified
from brain.connectors.github.sync_config_policy import parse_settings
from brain.core.connector_api import (
    PUBLIC,
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionUnknown,
)
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import NOW
from tests.connectors.github.sync_support import (
    API,
    GHES_API,
    START,
    StubClient,
    Ticks,
    answer,
    collaborator,
    collaborators_url,
    config,
    fixture,
    ok,
    org_object,
    org_url,
    permission_exchanges,
    record,
    ref,
    repo_team,
    repo_url,
    run,
    teams_url,
    tree_team,
    tree_url,
)

pytestmark = pytest.mark.anyio
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))
TREE = [tree_team(1), tree_team(10, 1), tree_team(11, 10), tree_team(12, 11), tree_team(20)]


def users(*ids: int, host: str = "github.com") -> list[str]:
    return [f"github:user/{host}/{n}" for n in ids]


def teams(*ids: int, host: str = "github.com") -> list[str]:
    return [f"github:team/{host}/{n}" for n in ids]


async def test_private_users_and_nested_teams() -> None:
    built = run(fixture("private_repository.json"))
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert built.urls() == [
        f"{API}/repositories/1001",
        f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100",
        f"{API}/repositories/1001/collaborators?affiliation=all&per_page=100&page=2",
        f"{API}/repositories/1001/teams?per_page=100",
        f"{API}/orgs/synthetic-org",
        f"{API}/orgs/synthetic-org/teams?per_page=100",
        f"{API}/orgs/synthetic-org/teams?per_page=100",  # read twice (M05-24 decision 7)
        f"{API}/repositories/1001/teams?per_page=100",
    ]
    assert evidence.principal_strings() == sorted(teams(10, 11, 12) + users(7, 8, 9))
    assert evidence.read_at == START
    built.transport.assert_all_used()


async def test_internal_adds_org_members() -> None:
    value = record(1001, visibility="internal", private=True)
    built = run(permission_exchanges(1001, value, [collaborator(7)], []))
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert evidence.principal_strings() == sorted(["github:org-members/github.com/500", *users(7)])


@pytest.mark.parametrize(("api", "host"), [(API, "github.com"), (GHES_API, "ghes.example.test")])
@pytest.mark.parametrize("anonymous", [True, False])
async def test_public_reads_no_listing(api: str, host: str, anonymous: bool) -> None:
    built = run(
        [ok(repo_url(1001, api), record(1001, visibility="public"))],
        settings=config(api_url=api, anonymous_public=anonymous),
    )
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    expected = PUBLIC if anonymous else f"github:instance-users/{host}"
    assert evidence.principal_strings() == [expected]
    assert built.urls() == [repo_url(1001, api)]


@pytest.mark.parametrize("visibility", ["private", "internal", "public"])
async def test_disabled_reads_no_listing(visibility: str) -> None:
    value = record(1001, visibility=visibility, disabled=True)
    built = run([ok(repo_url(1001), value)])
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert evidence.principal_strings() == []
    assert built.urls() == [repo_url(1001)]


async def test_tree_only_with_teams() -> None:
    built = run(permission_exchanges(1001, record(1001), [collaborator(7)], []))
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert evidence.principal_strings() == users(7)
    assert built.urls() == [repo_url(1001), collaborators_url(1001), teams_url(1001)]
    # A team without read still needs the tree (it is checked against it).
    built = run(permission_exchanges(1001, record(1001), [], [repo_team(20, pull=False)], TREE))
    assert (
        await built.connector.permissions(built.source, ref(1001, built))
    ).principal_strings() == []
    assert built.urls()[-1] == tree_url()


async def test_read_at_before_first_request() -> None:
    built = run(fixture("private_repository.json"))
    evidence = await built.connector.permissions(built.source, ref(1001, built))
    assert built.ticks.calls == 1
    assert built.ticks.log == [0]  # no request asked before the clock was read
    assert evidence.read_at == START
    # The exported function, called directly as M05-4 and M05-8 will.
    again = run(fixture("private_repository.json"))
    direct = Ticks(transport=again.transport)
    client = GitHubClient(again.source, clock=again.clock, sleep=again.clock.sleep)
    settings = parse_settings(again.source.config)
    evidence = await repository_permissions(client, settings, 1001, now=direct)
    assert direct.calls == 1
    assert direct.log == [0]
    assert evidence.read_at == START
    assert len(again.urls()) == 8


async def _unknown(exchanges: list[Exchange], message: str | None = None) -> Any:
    built = run(exchanges)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref(1001, built))
    if message is not None:
        assert str(raised.value) == message
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    return built


@pytest.mark.parametrize("owner_id", [999, True, "500", None])
async def test_record_of_other_owner_unknown(owner_id: Any) -> None:
    built = await _unknown([ok(repo_url(1001), record(1001, owner_id=owner_id))], fail.OUT_OF_SCOPE)
    assert built.urls() == [repo_url(1001)]


async def test_record_without_owner_unknown() -> None:
    value = record(1001)
    del value["owner"]
    await _unknown([ok(repo_url(1001), value)], fail.OUT_OF_SCOPE)
    await _unknown([ok(repo_url(1001), [value])], fail.OUT_OF_SCOPE)


async def test_record_of_other_id_unknown() -> None:
    value = record(1002, visibility="public")
    await _unknown([ok(repo_url(1001), value)], fail.OTHER_REPOSITORY)
    other = record(1002)
    await _unknown(permission_exchanges(1001, other, [collaborator(7)], []), fail.OTHER_REPOSITORY)


async def test_record_id_checked_before_any_listing() -> None:
    """A private record of another id, or with ``id: true``, reads no listing at all."""
    built = await _unknown([ok(repo_url(1001), record(1002))], fail.OTHER_REPOSITORY)
    assert built.urls() == [repo_url(1001)]
    flagged = record(1001)
    flagged["id"] = True
    built = await _unknown([ok(repo_url(1001), flagged)], fail.OTHER_REPOSITORY)
    assert built.urls() == [repo_url(1001)]


async def test_record_api_error_unknown() -> None:
    await _unknown([answer(repo_url(1001), 200, (("Content-Type", "text/html"),))], fail.UNREADABLE)
    bad_json = Exchange(
        "GET", repo_url(1001), 200, (("Content-Type", "application/json"),), b"{not json"
    )
    await _unknown([bad_json], fail.UNREADABLE)


async def test_org_check_before_tree() -> None:
    exchanges = [
        ok(repo_url(1001), record(1001)),
        ok(collaborators_url(1001), [collaborator(7)]),
        ok(teams_url(1001), [repo_team(10)]),
        ok(org_url(), org_object(org_id=501)),
    ]
    built = await _unknown(exchanges, fail.UNREADABLE)
    assert tree_url() not in built.urls()
    assert built.urls()[-1] == org_url()


@pytest.mark.parametrize("status", [404, 410, 403])
async def test_repository_gone_and_denied(status: int) -> None:
    built = run([answer(repo_url(1001), status)])
    expected = ItemDenied if status == 403 else ItemGone
    with pytest.raises(expected):
        await built.connector.permissions(built.source, ref(1001, built))
    dropped = run([answer(repo_url(1001), 403, DROPPED_LIMIT)])
    with pytest.raises(ItemDenied):
        await dropped.connector.permissions(dropped.source, ref(1001, dropped))


def _failing(where: str, failure: Exchange) -> list[Exchange]:
    found = [ok(repo_url(1001), record(1001))]
    steps = [
        ("collaborators", ok(collaborators_url(1001), [collaborator(7)])),
        ("teams", ok(teams_url(1001), [repo_team(10)])),
        ("org", ok(org_url(), org_object())),
        ("tree", ok(tree_url(), TREE)),
    ]
    for name, exchange in steps:
        if name == where:
            found.append(failure)
            return found
        found.append(exchange)
    return found


URLS = {"collaborators": collaborators_url(1001), "teams": teams_url(1001), "org": org_url()}
URLS["tree"] = tree_url()


def _bad_json(url: str) -> Exchange:
    return Exchange("GET", url, 200, (("Content-Type", "application/json"),), b"[1,")


FAILURES = {
    "403-dropped": lambda url: answer(url, 403, DROPPED_LIMIT),
    "403": lambda url: answer(url, 403),
    "404": lambda url: answer(url, 404),
    "json": _bad_json,
}


@pytest.mark.parametrize("where", ["collaborators", "teams", "org", "tree"])
@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES.keys())
async def test_listing_errors_unknown(where: str, failure: Any) -> None:
    await _unknown(_failing(where, failure(URLS[where])), fail.UNREADABLE)


@pytest.mark.parametrize("where", ["record", "collaborators", "teams", "org", "tree"])
async def test_operational_errors_propagate(where: str) -> None:
    url = repo_url(1001) if where == "record" else URLS[where]
    reset = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))

    def failing(failure: Exchange) -> list[Exchange]:
        return [failure] if where == "record" else _failing(where, failure)

    built = run(failing(answer(url, 403, reset)))
    with pytest.raises(RateLimited):
        await built.connector.permissions(built.source, ref(1001, built))
    built = run(failing(answer(url, 503, times=3)))
    with pytest.raises(ApiUnavailable):
        await built.connector.permissions(built.source, ref(1001, built))


@pytest.mark.parametrize(
    "value",
    ["repo/07", "repo/+7", "repo/\uff17", "repo/7/", "repo/0", "file/1", "repo/1001/x"],
)
async def test_unknown_external_id(value: str) -> None:
    built = run([])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ItemRef(value))
    assert str(raised.value) == fail.ITEM_ID
    assert built.urls() == []


async def test_not_modified_is_unknown() -> None:
    """A client that answers ``NotModified`` (it cannot without an ETag) gives no evidence."""

    class Stale(StubClient):
        async def get_object(self, path: Any, query: Any = (), *, etag: object = None) -> Any:
            return NotModified()

    stub = Stale({}, {})
    settings = parse_settings(config())
    with pytest.raises(PermissionUnknown):
        await repository_permissions(stub, settings, 1001, now=Ticks())
