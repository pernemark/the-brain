"""``permissions()``: what is read, users, memberships, freshness and bounds (M06-6 criteria 6,
10 and 11, decisions 3 and 11). Synthetic site under ``example.test``."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest

from brain.connectors.jira.access_model import Grants, Holder, SecurityLevel
from brain.core.connector_api import ItemGone, ItemRef, PermissionEvidence, PermissionUnknown
from brain.testing.fake_fetch import ReplayTransport

from .server import (
    EXPAND,
    NOW,
    FakeSite,
    IndexedTransport,
    Reads,
    api,
    auth,
    comment,
    connector,
    grant,
    group,
    issue,
    project,
    reply,
    serve,
    source,
    status,
    user,
    values,
)

pytestmark = pytest.mark.anyio
Json = Any
ISSUE = ItemRef("20000", "ALPHA/ALPHA-1")
COMMENT = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
PROJECT = ItemRef("project:10000", "ALPHA")


def _site(grants: list[Json], **more: Json) -> FakeSite:
    fields = more.pop("fields", {})
    return FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000", **fields)],
        comments=more.pop("comments", {"20000": [comment("30000")]}),
        grants={"10000": grants},
        **more,
    )


async def _evidence(
    site: FakeSite,
    ref: ItemRef = ISSUE,
    reads: Reads | None = None,
    clock: Callable[[], datetime] | None = None,
    transport: ReplayTransport | None = None,
) -> tuple[PermissionEvidence, ReplayTransport]:
    transport = transport or serve(site)
    found = await connector(reads or Reads(), clock).permissions(source(transport, "ALPHA"), ref)
    return found, transport


def _reasons(caplog: pytest.LogCaptureFixture) -> dict[str, int]:
    for record in reversed(caplog.records):
        fields = getattr(record, "fields", {})
        if "reasons" in fields:
            return dict(fields["reasons"])
    raise AssertionError("no permissions record")


def _level(*holders: Holder, at: datetime = NOW) -> Reads:
    return Reads(levels={("10000", "10100"): SecurityLevel("10100", Grants(holders, True, at))})


# criterion 10 -----------------------------------------------------------------------------------


async def test_security_null_and_absent() -> None:
    grants = [grant({"type": "applicationRole"})]
    evidence, _ = await _evidence(_site(grants))
    assert values(evidence) == {auth()}
    site = _site(grants)
    del site.issues[0]["fields"]["security"]
    with pytest.raises(PermissionUnknown):
        await _evidence(site)


async def test_level_needs_documented_reads() -> None:
    site = _site([grant({"type": "applicationRole"})], fields={"security": {"id": "10100"}})
    site.levels = {"10000": ["10100"]}
    site.groups = {"team": [{"key": "u1"}]}
    site.users = {"u1": {"key": "u1", "active": True}}
    transport = serve(site)
    with pytest.raises(PermissionUnknown):
        await connector().permissions(source(transport, "ALPHA"), ISSUE)
    with pytest.raises(PermissionUnknown):
        await connector().permissions(source(transport, "ALPHA"), COMMENT)
    evidence, _ = await _evidence(site, reads=_level(Holder("group", "team")))
    assert values(evidence) == {group("team")}
    with pytest.raises(PermissionUnknown):  # grants read for another level only
        await _evidence(
            site, reads=Reads(levels={("10000", "10101"): _level().levels[("10000", "10100")]})
        )


async def test_project_and_issue_must_agree() -> None:
    grants = [grant({"type": "applicationRole"})]
    site = _site(grants)
    site.extra.append(reply(api("project", "10000"), project("10001", "ALPHA")))
    with pytest.raises(PermissionUnknown):
        await _evidence(site)
    # A comment of another issue: that issue's comment resource answers 404.
    site = _site(grants, comments={"20001": [comment("30000")]})
    site.issues.append(issue("20001", "ALPHA-2", "10000"))
    site.extra.append(status(api("issue", "20000", "comment", "30000"), 404))
    with pytest.raises(ItemGone):
        await _evidence(site, COMMENT)
    # A comment resource answering with another comment.
    site = _site(grants)
    site.extra.append(reply(api("issue", "20000", "comment", "30000"), comment("30009")))
    with pytest.raises(PermissionUnknown):
        await _evidence(site, COMMENT)
    # An issue of a project that is not configured.
    site = _site(grants)
    site.projects.append(project("10009", "OTHER"))
    site.issues[0]["fields"]["project"] = {"id": "10009", "key": "OTHER"}
    with pytest.raises(PermissionUnknown):
        await _evidence(site)


async def test_only_named_roles_read(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="brain.connectors.jira")
    grants = [
        grant({"type": "projectRole", "parameter": "10002"}),
        grant({"type": "group", "parameter": "g"}),
    ]
    site = _site(
        grants, roles={("10000", "10002"): 404, ("10000", "10003"): {"id": 10003, "actors": []}}
    )
    evidence, transport = await _evidence(site)
    assert values(evidence) == {group("g")}
    asked = transport.urls_asked()
    assert api("project", "10000", "role", "10002") in asked
    assert not any("/role/10003" in url for url in asked)
    assert _reasons(caplog).get("role_unknown") == 1
    assert not any("Developers" in v or "10002" in v for v in values(evidence))


async def test_comment_visibility_narrows() -> None:
    grants = [
        grant({"type": "group", "parameter": "Readers"}),
        grant({"type": "group", "parameter": "Team"}),
    ]
    site = _site(
        grants,
        comments={"20000": [comment("30000", visibility={"type": "group", "value": "Team"})]},
        groups={"readers": [{"key": "u1"}], "team": [{"key": "u2"}]},
        users={"u1": {"key": "u1", "active": True}, "u2": {"key": "u2", "active": True}},
    )
    issue_evidence, _ = await _evidence(site)
    comment_evidence, _ = await _evidence(site, COMMENT)
    assert values(issue_evidence) == {group("readers"), group("team")}
    assert values(comment_evidence) == {group("team")}
    for broken in (
        {"type": "group", "value": ""},
        {"type": "group"},
        {"type": "user", "value": "x"},
        {"type": "group", "value": "Team", "extra": 1},
        "Team",
        None,
    ):
        bad = _site(grants, comments={"20000": [comment("30000", visibility=broken)]})
        with pytest.raises(PermissionUnknown):
            await _evidence(bad, COMMENT)


async def test_role_visibility_resolves_by_exact_name() -> None:
    grants = [grant({"type": "applicationRole"})]
    role = {
        "id": 10002,
        "name": "Dev",
        "actors": [{"type": "atlassian-group-role-actor", "name": "Devs"}],
    }
    site = _site(
        grants,
        comments={"20000": [comment("30000", visibility={"type": "role", "value": "Dev"})]},
        role_list=[{"id": 10002, "name": "Dev"}, {"id": 10003, "name": "dev"}],
        roles={("10000", "10002"): role},
    )
    evidence, _ = await _evidence(site, COMMENT)
    assert values(evidence) == {group("devs")}
    site.comments["20000"][0]["visibility"]["value"] = "DEV"
    evidence, _ = await _evidence(site, COMMENT)
    assert values(evidence) == set()


async def test_no_browse_grant_is_nobody() -> None:
    grants = [
        grant({"type": "group", "parameter": "g"}, "BROWSE"),
        grant({"type": "anyone"}, "ADMINISTER_PROJECTS"),
    ]
    evidence, _ = await _evidence(_site(grants))
    assert evidence.principals == frozenset()


async def test_duplicate_keys_are_unknown() -> None:
    scheme_url = api("project", "10000", "permissionscheme", query=[("expand", EXPAND)])
    for raw in (
        b'{"permissions": [{"holder": {"type": "anyone"}, "holder": {"type": "group",'
        b' "parameter": "g"}, "permission": "BROWSE_PROJECTS"}]}',
        b'{"permissions": [{"holder": {"type": "anyone"}, "permission": "ADMINISTER",'
        b' "permission": "BROWSE_PROJECTS"}]}',
    ):
        site = _site([])
        site.extra.append(reply(scheme_url, raw))
        with pytest.raises(PermissionUnknown):
            await _evidence(site)


# criterion 11 -----------------------------------------------------------------------------------


def _user_grant(key: str | None = None, name: str | None = None) -> Json:
    found: dict[str, str] = {}
    if key is not None:
        found["key"] = key
    if name is not None:
        found["name"] = name
    return grant({"type": "user", "parameter": "ignored", "user": found})


async def test_user_states_exact() -> None:
    keys = ["u-true", "u-false", "u-missing", "u-404", "u-other", "u-case"]
    site = _site(
        [_user_grant(k) for k in keys],
        users={
            "u-true": {"key": "u-true", "active": True},
            "u-false": {"key": "u-false", "active": False},
            "u-missing": {"key": "u-missing"},
            "u-404": 404,
            "u-other": {"key": "u-another", "active": True},
            "u-case": {"key": "U-CASE", "active": True},
        },
    )
    evidence, _ = await _evidence(site)
    assert values(evidence) == {user("u-true")}


async def test_lookup_by_name_needs_matching_name(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="brain.connectors.jira")
    site = _site(
        [
            _user_grant(name="alice"),
            _user_grant(name="bob"),
            _user_grant(name="carol"),
            grant({"type": "projectLead"}),
        ],
        names={
            "alice": {"name": "Alice", "key": "k-alice", "active": True},
            "bob": {"name": "bob", "key": "k-bob", "active": True},
            "carol": {"name": "carol", "key": "k-carol"},
        },
        users={"k-carol": {"key": "k-carol", "active": True}},
    )
    site.projects[0]["lead"] = {"name": "JIRA-CANARY-30"}
    evidence, _ = await _evidence(site)
    assert values(evidence) == {user("k-bob")}
    reasons = _reasons(caplog)
    assert reasons.get("user_unresolved", 0) >= 2  # alice (name differs) and the lead
    assert "user_state_unknown" in reasons  # carol: the lookup gave no state


async def test_memberships_read_only_for_unsound_groups(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="brain.connectors.jira")
    site = _site(
        [grant({"type": "group", "parameter": "A"}), grant({"type": "group", "parameter": "B"})],
        fields={"security": {"id": "10100"}},
        levels={"10000": ["10100"]},
        groups={"b": [{"key": "u1"}, {"name": "no key"}]},
        users={"u1": {"key": "u1", "active": True}},
    )
    evidence, transport = await _evidence(
        site, reads=_level(Holder("group", "a"), Holder("user", None, None))
    )
    members = [u for u in transport.urls_asked() if "/group/member?" in u]
    assert len(members) == 1
    assert "groupname=b&" in members[0]
    assert values(evidence) == {group("a")}
    assert _reasons(caplog).get("listing_incomplete") == 1


async def test_read_at_is_oldest_part() -> None:
    grants = [_user_grant("u1"), grant({"type": "group", "parameter": "g"})]
    site = _site(
        grants,
        fields={"security": {"id": "10100"}},
        levels={"10000": ["10100"]},
        users={"u1": {"key": "u1", "active": True}},
        groups={"g": [{"key": "u1"}]},
    )
    reads = _level(Holder("user", None, None), Holder("group", "g"))
    transport = serve(site)
    await _evidence(site, reads=reads, transport=transport)
    user_read = api("user", query=[("key", "u1")])
    before = transport.urls_asked().index(user_read)
    old = NOW - timedelta(days=30)

    def clock() -> datetime:
        return old if len(transport.asked) == before else NOW

    transport.asked.clear()
    evidence, _ = await _evidence(site, reads=reads, clock=clock, transport=transport)
    assert evidence.read_at == old
    level_old = _level(Holder("user", None, None), Holder("group", "g"), at=old - timedelta(days=1))
    evidence, _ = await _evidence(site, reads=level_old)
    assert evidence.read_at == old - timedelta(days=1)
    site_old = _level(Holder("group", "g"))
    site_old.site_at = old - timedelta(days=2)
    evidence, _ = await _evidence(site, reads=site_old)
    assert evidence.read_at == old - timedelta(days=2)
    # A username lookup 30 days older than every other part.
    named = _site(
        [_user_grant(name="n1"), grant({"type": "group", "parameter": "g"})],
        names={"n1": {"name": "n1", "key": "k1", "active": True}},
        groups={"g": [{"key": "k1"}]},
    )
    transport = serve(named)
    await _evidence(named, transport=transport)
    lookup_at = transport.urls_asked().index(api("user", query=[("username", "n1")]))

    def lookup_clock() -> datetime:
        return old if len(transport.asked) == lookup_at else NOW

    transport.asked.clear()
    evidence, _ = await _evidence(named, clock=lookup_clock, transport=transport)
    assert values(evidence) == {group("g"), user("k1")}
    assert evidence.read_at == old


async def test_never_public_with_factory_reads() -> None:
    site = _site([grant({"type": "anyone"})])
    for ref in (ISSUE, COMMENT, PROJECT):
        transport = serve(site)
        evidence = await connector().permissions(source(transport, "ALPHA"), ref)
        assert values(evidence) == {auth()}
    evidence, _ = await _evidence(site, reads=Reads(anonymous=True))
    assert values(evidence) == {"public"}


async def test_bounds_and_budget(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="brain.connectors.jira")
    # 1,001 users: the first 1,000 in sorted order are read; the last gives no principal.
    keys = [f"u{n:04d}" for n in range(1001)]
    site = _site(
        [_user_grant(k) for k in keys], users={k: {"key": k, "active": True} for k in keys}
    )
    evidence, transport = await _evidence(site, transport=IndexedTransport(site.exchanges()))
    assert values(evidence) == {user(k) for k in keys[:1000]}
    assert api("user", query=[("key", "u1000")]) not in transport.urls_asked()
    # 21 unsound groups: the 21st (in sorted order) is not read.
    names = [f"g{n:02d}" for n in range(21)]
    site = _site(
        [grant({"type": "group", "parameter": n}) for n in names],
        fields={"security": {"id": "10100"}},
        levels={"10000": ["10100"]},
        groups={n: [{"key": "u1"}] for n in names},
        users={"u1": {"key": "u1", "active": True}},
    )
    caplog.clear()
    evidence, transport = await _evidence(site, reads=_level(Holder("user", None, None)))
    members = [u for u in transport.urls_asked() if "/group/member?" in u]
    assert len(members) == 20
    assert not any("groupname=g20&" in u for u in members)
    assert _reasons(caplog).get("membership_unknown") == 1
    # More than 100 roles named, every one served: unknown for the bound alone.
    ids = [str(10000 + n) for n in range(101)]
    roles = [grant({"type": "projectRole", "parameter": rid}) for rid in ids]
    actors = [{"type": "atlassian-group-role-actor", "name": "g"}]
    served = {("10000", rid): {"id": int(rid), "name": f"r{rid}", "actors": actors} for rid in ids}
    with pytest.raises(PermissionUnknown):
        await _evidence(_site(roles, roles=served))
    evidence, _ = await _evidence(_site(roles[:100], roles=served))
    assert values(evidence) == {group("g")}
    # A membership listing of 5,000 members or more is cut short: incomplete.
    big = [{"key": f"m{n:04d}"} for n in range(5050)]
    site = _site(
        [grant({"type": "group", "parameter": "big"})],
        fields={"security": {"id": "10100"}},
        levels={"10000": ["10100"]},
        groups={"big": big},
        users={f"m{n:04d}": {"key": f"m{n:04d}", "active": True} for n in range(1000)},
    )
    caplog.clear()
    await _evidence(
        site, reads=_level(Holder("user", None, None)), transport=IndexedTransport(site.exchanges())
    )
    assert _reasons(caplog).get("listing_incomplete") == 1
    # A server that pages one member at a time passes the request budget: unknown.
    slow = [{"key": f"s{n:04d}"} for n in range(4000)]
    site = _site(
        [grant({"type": "group", "parameter": "slow"})],
        fields={"security": {"id": "10100"}},
        levels={"10000": ["10100"]},
    )
    pages = []
    for start in range(4000):
        query = [
            ("groupname", "slow"),
            ("includeInactiveUsers", "false"),
            ("startAt", str(start)),
            ("maxResults", "50"),
        ]
        body = {"startAt": start, "maxResults": 50, "isLast": False, "values": [slow[start]]}
        pages.append(reply(api("group", "member", query=query), body))
    transport = IndexedTransport([*pages, *site.exchanges()])
    with pytest.raises(PermissionUnknown):
        await _evidence(site, reads=_level(Holder("user", None, None)), transport=transport)
    assert len(transport.sent) == 3500
