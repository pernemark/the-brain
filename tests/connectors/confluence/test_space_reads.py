"""The groups that may view a space, through the factory's own reads (M06-19). Synthetic: every
name, key and host is invented; the answers have the shapes of the vendor's 9.1 reference."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from brain.core.connector_api import (
    PUBLIC,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    RateLimited,
)
from brain.testing.fake_fetch import Exchange

from .server import (
    FakeSite,
    api,
    attachment,
    factory,
    group,
    member_pages,
    page,
    permission,
    reply,
    restriction,
    serve,
    source,
    space_body,
    status,
    values,
)

pytestmark = pytest.mark.anyio

PERMISSIONS = ("space", "ALPHA", "permissions")
LIST = api(*PERMISSIONS)
ANONYMOUS = api(*PERMISSIONS, "anonymous")


def of_group(name: str) -> str:
    return api(*PERMISSIONS, "group", name)


def viewer(name: str, **more: str) -> Any:
    return permission("ALPHA", name, **more)


def site(viewers: Sequence[str] = ("staff",), **more: Any) -> FakeSite:
    found = FakeSite(
        spaces={"ALPHA": space_body("ALPHA")},
        contents=[page("1001", "ALPHA")],
        viewers={"ALPHA": list(viewers)},
    )
    for key, value in more.items():
        setattr(found, key, value)
    return found


async def evidence(given: FakeSite, *extra: Exchange) -> tuple[PermissionEvidence, list[str]]:
    """What the factory's connector gives for page 1001, and the space permission requests."""
    transport = serve(given, *extra)
    found = await factory().permissions(source(transport, "ALPHA"), ItemRef("1001", "ALPHA/x"))
    return found, [url for url in transport.urls_asked() if url.startswith(LIST)]


async def test_each_group_is_asked_for_by_its_name() -> None:
    found, asked = await evidence(site(["staff", "devs"]))
    assert values(found) == {group("staff"), group("devs")}
    assert asked == [LIST, ANONYMOUS, of_group("devs"), of_group("staff")]


@pytest.mark.parametrize(
    "answer",
    [
        [],
        [viewer("devs", target="page")],
        [viewer("devs", operation="administer")],
        [viewer("devs", operation="export")],
        [permission("BETA", "devs")],
        [viewer("others")],
        [viewer("devs", kind="user")],
        404,
    ],
    ids=[
        "nothing",
        "page",
        "administer",
        "export",
        "another space",
        "another group",
        "not a group",
        "404",
    ],
)
async def test_the_list_alone_is_no_grant(answer: Any) -> None:
    url = of_group("devs")
    own = status(url, answer) if answer == 404 else reply(url, answer)
    found, _ = await evidence(site(["staff", "devs"]), own)
    assert values(found) == {group("staff")}


@pytest.mark.parametrize(
    "entry",
    [
        viewer("devs", target="page"),
        viewer("devs", operation="administer"),
        viewer("devs", operation="unheard-of"),
        permission("BETA", "devs"),
        viewer("devs", kind="user"),
        viewer("devs", kind="anonymous"),
    ],
    ids=["page", "administer", "unknown", "another space", "a user", "anonymous"],
)
async def test_what_the_list_gives_nobody_is_not_asked(entry: Any) -> None:
    """``devs`` may view by its own answer, so an entry wrongly taken would show."""
    found, asked = await evidence(
        site(),
        reply(LIST, [viewer("staff"), entry]),
        reply(of_group("devs"), [viewer("devs")]),
    )
    assert values(found) == {group("staff")}
    assert of_group("devs") not in asked


async def test_a_space_for_users_alone_is_for_nobody() -> None:
    found, asked = await evidence(site(), reply(LIST, [viewer("Ann Example", kind="user")]))
    assert values(found) == set()
    assert asked == [LIST, ANONYMOUS]


MALFORMED: list[Any] = [
    {"results": []},
    None,
    "",
    [None],
    [{"subject": {"type": "group", "displayName": "devs"}, "spaceKey": "ALPHA"}],
    [{"operation": {"targetType": "space", "operationKey": "read"}, "spaceKey": "ALPHA"}],
    [{k: v for k, v in viewer("devs").items() if k != "spaceKey"}],
    [viewer("devs") | {"operation": {"targetType": "space"}}],
    [viewer("devs") | {"subject": {"displayName": "devs"}}],
    [viewer("devs") | {"subject": {"type": "group"}}],
]


@pytest.mark.parametrize("url", [LIST, ANONYMOUS, of_group("devs")])
@pytest.mark.parametrize("code", [401, 403, 410, 500, 302])
async def test_a_refused_read_leaves_the_space_unknown(url: str, code: int) -> None:
    with pytest.raises(PermissionUnknown):
        await evidence(site(["staff", "devs"]), status(url, code))


@pytest.mark.parametrize("url", [LIST, ANONYMOUS])
async def test_a_missing_listing_leaves_the_space_unknown(url: str) -> None:
    """The listing as 404 is a Confluence before 9.1: all hidden."""
    with pytest.raises(PermissionUnknown):
        await evidence(site(["staff", "devs"]), status(url, 404))


async def test_before_9_1_everything_is_hidden() -> None:
    with pytest.raises(PermissionUnknown):
        await evidence(
            FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=[page("1001", "ALPHA")])
        )


@pytest.mark.parametrize("url", [LIST, ANONYMOUS, of_group("devs")])
@pytest.mark.parametrize("body", MALFORMED)
async def test_a_malformed_read_leaves_the_space_unknown(url: str, body: Any) -> None:
    with pytest.raises(PermissionUnknown):
        await evidence(site(["staff", "devs"]), reply(url, body))


@pytest.mark.parametrize("url", [LIST, ANONYMOUS, of_group("devs")])
async def test_a_429_is_the_limit_of_the_source(url: str) -> None:
    body = json.dumps({}).encode()
    limited = Exchange("GET", url, 429, (("Retry-After", "3600"),), body)
    with pytest.raises(RateLimited) as caught:
        await evidence(site(["staff", "devs"]), limited)
    assert caught.value.retry_after == 3600


async def test_case_and_encoding_of_names() -> None:
    name = "Team/A 100% sure"
    found, asked = await evidence(site([name, "DEVS"]))
    assert values(found) == {group(name.lower()), group("devs")}
    assert of_group(name) in asked
    assert "Team%2FA%20100%25%20sure" in of_group(name)
    both, asked = await evidence(site(["devs", "Devs"]))
    assert values(both) == {group("devs")}
    assert len(asked) == 3


@pytest.mark.parametrize("name", [".", ".."])
async def test_a_name_never_requested_is_left_out(name: str) -> None:
    listed = reply(LIST, [viewer("staff"), viewer(name)])
    found, asked = await evidence(site(), listed)
    assert values(found) == {group("staff")}
    assert asked == [LIST, ANONYMOUS, of_group("staff")]


async def test_anonymous_access_never_makes_public() -> None:
    anonymous = reply(ANONYMOUS, [viewer("Anonymous", kind="anonymous")])
    found, _ = await evidence(site(), anonymous)
    assert values(found) == {group("staff")}
    assert PUBLIC not in values(found)


async def test_nothing_is_kept_between_two_calls() -> None:
    transport = serve(site(["staff"]))
    given = source(transport, "ALPHA")
    connector = factory()
    for _ in range(2):
        await connector.permissions(given, ItemRef("1001", "ALPHA/x"))
    assert [u for u in transport.urls_asked() if u.startswith(LIST)] == 2 * [
        LIST,
        ANONYMOUS,
        of_group("staff"),
    ]


async def test_201_groups_and_every_other_bound(caplog: pytest.LogCaptureFixture) -> None:
    """200 groups are asked for; with 1,000 ancestors and 50 groups of 50 member pages the call
    stays within its budget."""
    names = [f"g{n:03}" for n in range(201)]
    chain = [{"id": str(n), "type": "page", "status": "current"} for n in range(1, 1001)]
    holder = page("5000", "ALPHA", ancestors=chain)
    given = site(names, contents=[holder, attachment("att6000", holder)])
    given.restrictions["att6000"] = restriction(groups=["g000"])
    extra: list[Exchange] = []
    for name in names[1:51]:
        for start in range(50):
            body = {
                "results": [{"type": "known", "userKey": f"u{start}"}],
                "start": start,
                "limit": 200,
                "size": 1,
                "_links": {"next": "/more"},
            }
            query = [("start", str(start)), ("limit", "200")]
            extra.append(reply(api("group", name, "member", query=query), body))
    given.groups = {"g000": []}
    extra += member_pages("g000", [])
    rule = json.dumps(restriction()).encode()
    for n in range(1, 1001):
        url = api(
            "content",
            str(n),
            "restriction",
            "byOperation",
            query=[("expand", "read.restrictions.user,read.restrictions.group")],
        )
        extra.append(Exchange("GET", url, 200, (("Content-Type", "application/json"),), rule))
    transport = serve(given, *extra)
    caplog.set_level("INFO")
    found = await factory().permissions(source(transport, "ALPHA"), ItemRef("att6000", "ALPHA/x"))
    assert values(found) == {group("g000")}
    asked = [u for u in transport.urls_asked() if u.startswith(of_group("g")[:-1])]
    assert asked == [of_group(name) for name in names[:200]]
    fields = [getattr(r, "fields", {}) for r in caplog.records]
    reasons = next(f["reasons"] for f in fields if "reasons" in f)
    assert reasons["listing_incomplete"] >= 1
    assert len(transport.asked) == 3707


async def reasons(
    given: FakeSite, caplog: pytest.LogCaptureFixture, *extra: Exchange
) -> tuple[set[str], dict[str, int]]:
    """The principals, and why the factory's connector says they are not exact."""
    caplog.clear()
    caplog.set_level("DEBUG")
    found, _ = await evidence(given, *extra)
    fields = [getattr(r, "fields", {}) for r in caplog.records]
    return values(found), next(f["reasons"] for f in fields if "reasons" in f)


async def test_a_whole_listing_is_exact(caplog: pytest.LogCaptureFixture) -> None:
    assert await reasons(site(["staff"]), caplog) == ({group("staff")}, {})


async def test_a_201st_group_marks_the_listing(caplog: pytest.LogCaptureFixture) -> None:
    names = [f"g{n:03}" for n in range(201)]
    found, why = await reasons(site(names), caplog)
    assert found == {group(name) for name in names[:200]}
    assert why == {"listing_incomplete": 1}


async def test_a_name_left_out_marks_the_listing(caplog: pytest.LogCaptureFixture) -> None:
    listed = reply(LIST, [viewer("staff"), viewer(".")])
    found = await reasons(site(), caplog, listed)
    assert found == ({group("staff")}, {"listing_incomplete": 1})


async def test_nothing_but_a_name_left_out_is_unknown() -> None:
    with pytest.raises(PermissionUnknown):
        await evidence(site(), reply(LIST, [viewer(".")]))


async def test_a_user_left_out_marks_the_listing(caplog: pytest.LogCaptureFixture) -> None:
    listed = reply(LIST, [viewer("staff"), viewer("Ann Example", kind="user")])
    found = await reasons(site(), caplog, listed)
    assert found == ({group("staff")}, {"entry_unknown": 1})
