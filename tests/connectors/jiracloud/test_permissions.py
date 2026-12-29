"""``permissions()`` over its reads (M06-12 criteria 6 and 10). Synthetic."""

from __future__ import annotations

import logging
from typing import Any

import pytest

from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
)

from .site import (
    AUTH,
    GATEWAY,
    A,
    G,
    Site,
    U,
    config,
    connector,
    group_holder,
    small_site,
    source,
    transport,
    user_holder,
    values,
)

pytestmark = pytest.mark.anyio

PROJECT = ItemRef("project:10000", "ALPHA")
ISSUE = ItemRef("20001", "ALPHA/ALPHA-1")
SECURED = ItemRef("20004", "ALPHA/ALPHA-4")
GROUP_COMMENT = ItemRef("comment:30002", "ALPHA/ALPHA-1/comment-30002")
ROLE_COMMENT = ItemRef("comment:30003", "ALPHA/ALPHA-3/comment-30003")
SECURED_COMMENT = ItemRef("comment:30004", "ALPHA/ALPHA-4/comment-30004")
STAFF, DEVS, DAN = "g-staff", "g-devs", "100000:dan"
ALICE = {"100000:ann", "100000:bob"}


async def read(site: Site, ref: ItemRef, **more: object) -> PermissionEvidence:
    jira, src = connector(), source(transport(site), config("ALPHA", "BETA", **more))
    return await jira.permissions(src, ref)


async def test_the_readers() -> None:
    site = small_site()
    everyone = {G(STAFF), G(DEVS), U(DAN)}
    assert values(await read(site, PROJECT)) == everyone
    assert values(await read(site, ISSUE)) == everyone
    assert values(await read(site, ROLE_COMMENT)) == {G(DEVS)}
    assert values(await read(site, GROUP_COMMENT)) == {U("100000:ann"), U("100000:cat")}


async def test_a_secured_issue_is_shown_to_its_level_only() -> None:
    site = small_site()
    assert values(await read(site, SECURED)) == {G(DEVS), U(DAN)}
    assert values(await read(site, SECURED_COMMENT)) == {G(DEVS), U(DAN)}
    site.projects["10000"].levels["11000"] = [user_holder(DAN)]
    assert values(await read(site, SECURED)) == {U(DAN)}
    site.projects["10000"].levels["11000"] = []
    assert values(await read(site, SECURED)) == set()


async def test_custom_fields_of_the_issue() -> None:
    site = small_site()
    site.accounts["100000:eve"] = (True, "atlassian")
    site.projects["10000"].grants = [
        {"type": "userCustomField", "parameter": "customfield_1", "value": "customfield_1"},
        {"type": "groupCustomField", "parameter": "customfield_2", "value": "customfield_2"},
    ]
    site.groups["g-field"] = ["100000:ann"]
    site.issues["20001"].fields = {
        "customfield_1": {"accountId": "100000:eve"},
        "customfield_2": [{"groupId": "g-field", "name": "CLOUD-CANARY"}, {"name": "no id"}],
    }
    assert values(await read(site, ISSUE)) == {U("100000:eve"), G("g-field")}


@pytest.mark.parametrize("ref", [ISSUE, GROUP_COMMENT], ids=["issue", "comment"])
async def test_an_absent_security_field_is_unknown(ref: ItemRef) -> None:
    site = small_site()
    site.issues["20001"].absent = {"security"}
    with pytest.raises(PermissionUnknown):
        await read(site, ref)


async def test_a_security_level_without_an_id_is_unknown() -> None:
    site = small_site()
    site.issues["20001"].fields = {"security": {}}
    with pytest.raises(PermissionUnknown):
        await read(site, ISSUE)


@pytest.mark.parametrize("value", [True, None, 0, "false"], ids=["true", "null", "zero", "text"])
@pytest.mark.parametrize("ref", [ISSUE, GROUP_COMMENT], ids=["issue", "comment"])
async def test_an_archived_issue_is_unknown(ref: ItemRef, value: object) -> None:
    site = small_site()
    site.issues["20001"].fields = {"archived": value}
    with pytest.raises(PermissionUnknown):
        await read(site, ref)


async def test_an_issue_that_is_not_archived() -> None:
    site = small_site()
    site.issues["20001"].fields = {"archived": False}
    assert values(await read(site, ISSUE)) == {G(STAFF), G(DEVS), U(DAN)}


@pytest.mark.parametrize(
    "more",
    [
        {"deleted": True},
        {"deleted": None},
        {"deleted": 0},
        {"archived": True},
        {"archived": None},
        {"archived": 0},
    ],
    ids=str,
)
@pytest.mark.parametrize("ref", [PROJECT, ISSUE], ids=["project", "issue"])
async def test_a_project_that_is_not_live_is_unknown(ref: ItemRef, more: dict[str, object]) -> None:
    site = small_site()
    site.projects["10000"].more = more
    with pytest.raises(PermissionUnknown):
        await read(site, ref)


@pytest.mark.parametrize("ref", [PROJECT, ISSUE, GROUP_COMMENT], ids=lambda r: r.external_id)
async def test_a_project_that_is_not_configured_is_unknown(ref: ItemRef) -> None:
    """An issue moved to such a project still answers, and so does its project."""
    jira, src = connector(), source(transport(small_site()), config("BETA"))
    with pytest.raises(PermissionUnknown):
        await jira.permissions(src, ref)


async def test_a_member_without_an_account_id_leaves_the_group_incomplete(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="brain.connectors.jiracloud")
    page = {"startAt": 0, "maxResults": 50, "isLast": True, "values": [{"active": True}]}
    site = small_site()
    await read(site, GROUP_COMMENT)
    assert "listing_incomplete" not in caplog.records[-1].__dict__["fields"]["reasons"]
    site.override = {"groupId=g-testers": (200, page)}
    await read(site, GROUP_COMMENT)
    assert caplog.records[-1].__dict__["fields"]["reasons"]["listing_incomplete"] == 1


async def test_a_role_answer_for_another_role_is_unknown() -> None:
    site = small_site()
    site.override = {"/role/10100": (200, {"id": 10101, "name": "x", "actors": []})}
    with pytest.raises(PermissionUnknown):
        await read(site, ISSUE)


# --- every read refused, missing and malformed ------------------------------------------------

FAILURES: list[tuple[int, Any]] = [
    (401, {}),
    (403, {}),
    (404, {}),
    (410, {}),
    (400, {}),
    (500, {}),
    (200, b"not json"),
    (200, None),
    (200, 7),
    (200, {}),
    (200, {"unexpected": True}),
]


def _fielded() -> Site:
    site = small_site()
    site.projects["10000"].grants.append(
        {"type": "userCustomField", "parameter": "customfield_1", "value": "customfield_1"}
    )
    site.issues["20004"].fields = {"customfield_1": None}
    site.issues["20003"].fields = {"customfield_1": None}
    site.issues["20001"].fields = {"customfield_1": None}
    return site


async def _asked(ref: ItemRef, **more: object) -> list[str]:
    site = _fielded()
    if more:
        site.api = GATEWAY
    wire = transport(site)
    jira, src = connector(), source(wire, config("ALPHA", "BETA", **more))
    await jira.permissions(src, ref)
    return wire.urls_asked()


@pytest.mark.parametrize(
    "ref",
    [PROJECT, SECURED, GROUP_COMMENT, ROLE_COMMENT, SECURED_COMMENT],
    ids=lambda r: r.external_id,
)
@pytest.mark.parametrize("gateway", [False, True], ids=["site", "gateway"])
async def test_each_read_failed_is_unknown(ref: ItemRef, gateway: bool) -> None:
    more = {"api_base_url": GATEWAY} if gateway else {}
    urls = await _asked(ref, **more)
    assert len(urls) == len(set(urls))  # one of each, so each override meets one read
    own = urls[1 if gateway else 0]
    if ref is SECURED_COMMENT or ref is GROUP_COMMENT or ref is ROLE_COMMENT:
        own = next(u for u in urls if "/comment/" in u)
    for url in urls:
        for status, body in FAILURES:
            site = _fielded()
            if gateway:
                site.api = GATEWAY
            site.override = {url.split("/rest/api/2")[1]: (status, body)}
            wire = transport(site)
            jira, src = connector(), source(wire, config("ALPHA", "BETA", **more))
            with pytest.raises((PermissionUnknown, ItemGone, ItemDenied)) as found:
                await jira.permissions(src, ref)
            if url != own:
                assert found.type is PermissionUnknown, (url, status, body)


# --- criterion 6: an answer for another account -----------------------------------------------


async def test_an_account_answer_must_name_the_account_asked() -> None:
    site = small_site()
    site.projects["10000"].grants = [user_holder("100000:bob")]
    site.issues["20001"].comments["30002"].visibility = {"type": "group", "identifier": "g-testers"}
    site.groups["g-testers"] = []
    assert values(await read(site, ISSUE)) == {U("100000:bob")}
    site.override = {
        "/user?accountId=": (
            200,
            {"accountId": "100000:eve", "active": True, "accountType": "atlassian"},
        )
    }
    assert values(await read(site, ISSUE)) == set()


# --- criterion 10: an application holder ------------------------------------------------------


@pytest.mark.parametrize(
    "expanded",
    [{}, {"key": None}, {"name": "CLOUD-CANARY"}, {"selectedByDefault": False}],
    ids=["empty", "null", "name", "other"],
)
@pytest.mark.parametrize("where", ["grant", "level"])
async def test_an_application_object_without_a_key_names_nobody(
    expanded: dict[str, object], where: str
) -> None:
    site = small_site()
    holder = {"type": "applicationRole", "applicationRole": expanded}
    ref = ISSUE
    if where == "grant":
        site.projects["10000"].grants = [holder]
    else:
        site.projects["10000"].grants = [{"type": "applicationRole"}]
        site.projects["10000"].levels["11000"] = [holder]
        ref = SECURED
    assert values(await read(site, ref)) == set()


async def test_an_application_holder() -> None:
    site = small_site()
    site.projects["10000"].grants = [{"type": "applicationRole"}]
    assert values(await read(site, ISSUE)) == {AUTH()}
    site.projects["10000"].grants = [
        {"type": "applicationRole", "parameter": "jira-software", "value": "jira-software"}
    ]
    assert values(await read(site, ISSUE)) == {A("jira-software")}


async def test_nothing_is_kept_between_calls() -> None:
    site = small_site()
    wire = transport(site)
    jira, src = connector(), source(wire, config("ALPHA"))
    await jira.permissions(src, ISSUE)
    first = len(wire.sent)
    site.projects["10000"].grants = [group_holder("g-devs")]
    assert values(await jira.permissions(src, ISSUE)) == {G(DEVS)}
    assert len(wire.sent) > first


@pytest.mark.parametrize(
    "ref",
    [
        ItemRef("x", "ALPHA"),
        ItemRef("comment:30001", None),
        ItemRef("comment:30001", "ALPHA/comment-1"),
    ],
    ids=["id", "path", "comment_path"],
)
async def test_a_reference_of_another_form(ref: ItemRef) -> None:
    with pytest.raises(PermissionUnknown):
        await read(small_site(), ref)


async def test_the_request_budget() -> None:
    site = small_site()
    groups = [f"g-{n}" for n in range(3)]
    site.groups = {g: [] for g in groups}
    many = [f"100000:u{n}" for n in range(1100)]
    site.accounts.update(dict.fromkeys(many, (True, "atlassian")))
    site.projects["10000"].grants = [group_holder("g-0")] + [user_holder(a) for a in many]
    site.issues["20001"].comments["30002"].visibility = {"type": "group", "identifier": "g-1"}
    wire = transport(site)
    jira, src = connector(), source(wire, config("ALPHA"))
    await jira.permissions(src, GROUP_COMMENT)
    assert len([u for u in wire.urls_asked() if "/user?" in u]) == 1000
