"""Requests of the Jira client: one origin, the credential, encoding and paging (M06-6 criteria
3, 4 and 7). Synthetic site under ``example.test``."""

from __future__ import annotations

import pytest

from brain.connectors.jira.errors import JiraError
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, PermissionUnknown
from brain.core.fetch_policy import parse_url
from brain.testing.fake_fetch import Exchange

from .server import (
    BASE,
    TOKEN,
    FakeSite,
    Reads,
    api,
    comment,
    connector,
    discover_jql,
    grant,
    issue,
    project,
    reply,
    search_page,
    serve,
    source,
    status,
    user,
    values,
)

pytestmark = pytest.mark.anyio
ELSEWHERE = "https://elsewhere.example.test/JIRA-CANARY-50"


def _site() -> FakeSite:
    return FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000")],
        comments={"20000": [comment("30000", visibility={"type": "group", "value": "Team"})]},
        grants={"10000": [grant({"type": "group", "parameter": "Readers"})]},
        groups={"team": [{"key": "u1", "self": ELSEWHERE}], "readers": [{"key": "u1"}]},
        users={"u1": {"key": "u1", "active": True}},
    )


async def _everything(site: FakeSite) -> list[str]:
    transport = serve(site)
    given = source(transport, "ALPHA")
    checked = connector(Reads())
    found = await checked.discover(given)
    for entry in found.items:
        await checked.fetch(given, entry.ref)
        await checked.permissions(given, entry.ref)
    return [hop.url for hop in transport.sent]


async def test_every_hop_is_the_base_origin() -> None:
    transport = serve(_site())
    given = source(transport, "ALPHA")
    checked = connector(Reads())
    found = await checked.discover(given)
    for entry in found.items:
        await checked.fetch(given, entry.ref)
        await checked.permissions(given, entry.ref)
    assert transport.sent
    for hop in transport.sent:
        assert hop.url.startswith(BASE + "/rest/api/2/"), hop.url
        assert hop.header("Accept") == "application/json"
        assert hop.header("Authorization") == f"Bearer {TOKEN}"


async def test_redirect_is_not_followed() -> None:
    moved = Exchange("GET", api("project", "ALPHA"), 302, (("Location", ELSEWHERE),), b"")
    transport = serve(_site(), moved)
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    assert [hop.url for hop in transport.sent] == [api("project", "ALPHA")]
    assert all(not url.startswith("https://elsewhere") for url in transport.urls_asked())


async def test_same_origin_redirect_is_not_followed() -> None:
    """Even a redirect to the base origin, which the fetch layer would allow, is not followed."""
    site = _site()
    moved = Exchange(
        "GET", api("project", "ALPHA"), 302, (("Location", api("project", "BETA")),), b""
    )
    transport = serve(site, moved, Exchange("GET", api("project", "BETA"), 200, (), b"{}"))
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    assert [hop.url for hop in transport.sent] == [api("project", "ALPHA")]


async def test_response_links_are_ignored() -> None:
    """``self`` links and a ``nextPage`` link pointing elsewhere are never requested."""
    site = _site()
    site.extra.append(
        search_page(discover_jql("10000"), 0, site.issues, nextPage=ELSEWHERE, self=ELSEWHERE)
    )
    for url in await _everything(site):
        assert url.startswith(BASE + "/"), url
        assert "elsewhere" not in url


async def test_token_only_as_credential() -> None:
    transport = serve(_site())
    given = source(transport, "ALPHA")
    await connector(Reads()).discover(given)
    for hop in transport.sent:
        assert TOKEN not in hop.url
        others = [value for name, value in hop.headers if name.lower() != "authorization"]
        assert not any(TOKEN in value for value in others)
        assert hop.address.is_global or str(hop.address) == "100.128.0.1"


async def test_html_error_bodies_keep_their_status() -> None:
    """``accept`` is left unset: a 404 or 401 with an HTML body still reaches the client."""
    site = _site()
    gone = status(api("issue", "20000", query=[("fields", _FIELDS)]), 404)
    denied = status(api("issue", "20001", query=[("fields", _FIELDS)]), 401)
    transport = serve(site, gone, denied)
    given = source(transport, "ALPHA")
    with pytest.raises(ItemGone):
        await connector().fetch(given, ItemRef("20000", "ALPHA/ALPHA-1"))
    with pytest.raises(ItemDenied):
        await connector().fetch(given, ItemRef("20001", "ALPHA/ALPHA-2"))


_FIELDS = (
    "project,archived,summary,issuetype,status,priority,resolution,labels,components,"
    "fixVersions,created,updated,duedate,description,reporter,assignee,issuelinks,parent,subtasks"
)
WEIRD = "a/b?c#d&e=f%g h..\u00e5"


async def test_values_are_one_encoded_value() -> None:
    """A group name and a username with reserved characters stay one encoded value; ``.``, ``..``
    and empty values are never requested, and the user or group stays unknown."""
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000")],
        comments={"20000": [comment("30000", visibility={"type": "group", "value": "Other"})]},
        grants={
            "10000": [
                grant({"type": "group", "parameter": WEIRD}),
                grant({"type": "group", "parameter": ".."}),
                grant({"type": "user", "user": {"name": WEIRD}}),
                grant({"type": "user", "user": {"name": "."}}),
                grant({"type": "user", "user": {"name": ".."}}),
            ]
        },
        groups={WEIRD.lower(): [{"key": "u1"}], "other": [{"key": "u1"}]},
        names={WEIRD: {"name": WEIRD, "key": "u2", "active": True}},
        users={"u1": {"key": "u1", "active": True}},
    )
    transport = serve(site)
    given = source(transport, "ALPHA")
    ref = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
    evidence = await connector(Reads()).permissions(given, ref)
    asked = transport.urls_asked()
    group = "a%2Fb%3Fc%23d%26e%3Df%25g%20h..%C3%A5"
    member = f"{BASE}/rest/api/2/group/member?groupname={group}&includeInactiveUsers=false"
    assert parse_url(member + "&startAt=0&maxResults=50").text in asked
    assert parse_url(f"{BASE}/rest/api/2/user?username={group}").text in asked
    for never in ("groupname=..&", "groupname=.&", "username=.", "username=..", "username=&"):
        assert not any(never in url for url in asked), never
    # u1 is listed in both groups; u2 (the looked-up name) only at the browse level.
    assert values(evidence) == {user("u1")}
    assert all("%2E%2E" not in url for url in asked)


async def test_inconsistent_page_raises() -> None:
    jql = discover_jql("10000")
    one = issue("20000", "ALPHA-1", "10000")
    cases = {
        "empty page not last": [search_page(jql, 0, [], total=5)],
        "another startAt": [search_page(jql, 0, [one], startAt=1)],
        "total below the count": [search_page(jql, 0, [one, one], total=1)],
        "isLast with a larger total": [search_page(jql, 0, [one], total=3, isLast=True)],
        "isLast not a bool": [search_page(jql, 0, [one], isLast="true")],
        "neither total nor isLast": [search_page(jql, 0, [one], total="absent")],
    }
    for name, extra in cases.items():
        site = FakeSite(projects=[project("10000", "ALPHA")], issues=[one])
        transport = serve(site, *extra)
        with pytest.raises(JiraError):
            await connector().discover(source(transport, "ALPHA"))
        searches = [u for u in transport.urls_asked() if "/search?" in u]
        assert len(searches) == 1, name


async def test_paging_advances_by_returned_count() -> None:
    jql = discover_jql("10000")
    issues = [issue(str(20000 + n), f"ALPHA-{n}", "10000") for n in range(45)]
    pages = [
        search_page(jql, 0, issues[:20], total=45),
        search_page(jql, 20, issues[20:40], total=45),
        search_page(jql, 40, issues[40:], total=45),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    found = await connector().discover(source(transport, "ALPHA"))
    starts = [
        u.split("startAt=")[1].split("&")[0] for u in transport.urls_asked() if "/search?" in u
    ]
    assert starts == ["0", "20", "40"]
    assert len([e for e in found.items if not e.ref.external_id.startswith("project:")]) == 45


async def test_member_paging_never_follows_links() -> None:
    site = _site()
    pages = [
        reply(
            api(
                "group",
                "member",
                query=[
                    ("groupname", "team"),
                    ("includeInactiveUsers", "false"),
                    ("startAt", "0"),
                    ("maxResults", "50"),
                ],
            ),
            {
                "startAt": 0,
                "maxResults": 50,
                "isLast": True,
                "values": [{"key": "u1"}],
                "nextPage": ELSEWHERE,
            },
        )
    ]
    transport = serve(site, *pages)
    ref = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
    await connector(Reads()).permissions(source(transport, "ALPHA"), ref)
    assert all(url.startswith(BASE) for url in transport.urls_asked())


async def test_unrequestable_issue_key_is_unknown() -> None:
    transport = serve(_site())
    ref = ItemRef("comment:30000", "ALPHA/%2E%2E/comment-30000")
    with pytest.raises(PermissionUnknown):
        await connector(Reads()).permissions(source(transport, "ALPHA"), ref)
    assert transport.asked == []
