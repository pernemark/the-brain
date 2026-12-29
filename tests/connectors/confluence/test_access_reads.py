"""``permissions()``: the chain, memberships, user states and freshness (M06-2 criteria 6, 10 and
11, decision 11). Synthetic site under ``example.test`` and a synthetic ``PermissionReads``."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

import pytest

from brain.connectors.confluence import access_reads, map_access
from brain.connectors.confluence.access_model import AccessInput, Grants
from brain.connectors.confluence.access_reads import SpaceGrants
from brain.core.connector_api import (
    ItemDenied,
    ItemGone,
    ItemRef,
    ItemTooLarge,
    PermissionUnknown,
)
from brain.testing.fake_fetch import Exchange, ReplayTransport

from .server import (
    BASE,
    JSON,
    NOW,
    RESTRICTION_EXPAND,
    FakeSite,
    Json,
    Reads,
    ancestor,
    api,
    attachment,
    blog,
    connector,
    grants,
    group,
    page,
    restriction,
    serve,
    source,
    space_body,
    user,
    values,
)

pytestmark = pytest.mark.anyio


def _restriction_url(ident: str) -> str:
    return api(
        "content", ident, "restriction", "byOperation", query=[("expand", RESTRICTION_EXPAND)]
    )


def _member_urls(transport: ReplayTransport) -> list[str]:
    prefix = BASE + "/rest/api/group/"
    return sorted(
        {u[len(prefix) :].split("/")[0] for u in transport.urls_asked() if u.startswith(prefix)}
    )


def _tree(depth: int, key: str = "ALPHA") -> list[Json]:
    """A chain of ``depth`` pages, each the child of the one before; the last is the item."""
    pages: list[Json] = []
    for n in range(depth):
        ident = str(1001 + n)
        pages.append(page(ident, key, ancestors=[ancestor(p) for p in pages]))
    return pages


def _site(*contents: Json, **more: Any) -> FakeSite:
    return FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=list(contents), **more)


async def _evidence(site: FakeSite, ident: str, reads: Reads | None = None, **kw: Any) -> Any:
    transport = serve(site)
    found = await connector(
        reads or Reads(active={"u1": True, "u2": True, "u3": True})
    ).permissions(source(transport, "ALPHA"), ItemRef(ident, "ALPHA/x"), **kw)
    return found, transport


async def test_whole_chain_is_read() -> None:
    """A page under three ancestors, restricted at the grandparent, carries the grandparent's
    level: only u1 is in both ``staff`` (the space) and ``team`` (the grandparent)."""
    pages = _tree(4)
    site = _site(*pages, restrictions={"1002": restriction(groups=["team"])})
    site.groups = {"team": ["u1", "u2"], "staff": ["u1", "u3"]}
    found, transport = await _evidence(site, "1004")
    assert values(found) == {user("u1")}
    for ident in ("1001", "1002", "1003", "1004"):
        assert _restriction_url(ident) in transport.urls_asked()
    # without the grandparent's restriction the space grant stands
    site.restrictions.clear()
    found, _ = await _evidence(site, "1004")
    assert values(found) == {group("staff")}


async def test_absent_ancestors_is_unknown() -> None:
    root = page("1001", "ALPHA")
    del root["ancestors"]
    with pytest.raises(PermissionUnknown):
        await _evidence(_site(root), "1001")
    found, _ = await _evidence(_site(page("1001", "ALPHA", ancestors=[])), "1001")
    assert values(found) == {group("staff")}
    bad: object
    for bad in ("x", None, {"0": {}}):
        with pytest.raises(PermissionUnknown):
            await _evidence(_site(page("1001", "ALPHA", ancestors=bad)), "1001")


def _without_start(which: str) -> Json:
    body = restriction(users=["u1"], groups=["team"])
    del body["read"]["restrictions"][which]["start"]
    return body


@pytest.mark.parametrize(
    "rule",
    [
        restriction(groups=["team"], start=25),
        restriction(groups=["team"], start="0"),
        restriction(groups=["team"], start=True),
        restriction(groups=["team"], start=0.0),
        _without_start("user"),
        _without_start("group"),
    ],
)
async def test_restriction_start_must_be_zero(rule: Json) -> None:
    pages = _tree(2)
    site = _site(*pages, restrictions={"1001": rule})
    site.groups = {"team": ["u1"], "staff": ["u1"]}
    with pytest.raises(PermissionUnknown):
        await _evidence(site, "1002")
    transport = serve(site)
    with pytest.raises(PermissionUnknown):
        await connector(Reads()).permissions(source(transport, "ALPHA"), ItemRef("1002", "x"))
    restriction_urls = [u for u in transport.urls_asked() if "/restriction/" in u]
    assert restriction_urls == [_restriction_url("1001")]
    assert not any("start=" in u for u in restriction_urls)


async def test_attachment_follows_container() -> None:
    pages = _tree(2)
    att = attachment("att2001", pages[1])
    site = _site(*pages, att, restrictions={"1001": restriction(groups=["team"])})
    site.groups = {"team": ["u1", "u2"], "staff": ["u1", "u3"]}
    found, transport = await _evidence(site, "att2001")
    assert values(found) == {user("u1")}
    for ident in ("1001", "1002", "att2001"):
        assert _restriction_url(ident) in transport.urls_asked()
    # its own level counts as well
    site.restrictions["att2001"] = restriction(users=["u3"])
    found, _ = await _evidence(site, "att2001")
    assert values(found) == set()
    # an attachment of a blog post
    post = blog("1003", "ALPHA")
    site = _site(post, attachment("att2002", post))
    found, _ = await _evidence(site, "att2002")
    assert values(found) == {group("staff")}


async def test_moved_out_of_space_is_unknown() -> None:
    moved = page("1001", "BETA")
    site = FakeSite(
        spaces={"ALPHA": space_body("ALPHA"), "BETA": space_body("BETA")}, contents=[moved]
    )
    with pytest.raises(PermissionUnknown):
        await _evidence(site, "1001")
    holder = page("1002", "ALPHA")
    att = attachment("att2001", holder)
    holder_moved = page("1002", "BETA")
    site = _site(att)
    site.contents.append(holder_moved)
    with pytest.raises(PermissionUnknown):
        await _evidence(site, "att2001")


async def test_bounds_and_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """1001 ancestors raise; past the request budget the call raises (the budget is a guard
    above every other bound, so it is lowered here to reach it)."""
    chain = [{"id": str(n), "type": "page", "status": "current"} for n in range(1, 1002)]
    item = page("9999", "ALPHA", ancestors=chain)
    found_site = _site(item)
    transport = serve(found_site)
    with pytest.raises(PermissionUnknown):
        await connector(Reads()).permissions(source(transport, "ALPHA"), ItemRef("9999", "x"))
    assert not any("/restriction/" in u for u in transport.urls_asked())
    item["ancestors"] = chain[:1000]
    rules = [
        Exchange(
            "GET", _restriction_url(str(n)), 200, JSON, json.dumps(restriction()).encode(), (), 1
        )
        for n in range(1, 1001)
    ]
    transport = serve(_site(item), *rules)
    found = await connector(Reads()).permissions(source(transport, "ALPHA"), ItemRef("9999", "x"))
    assert values(found) == {group("staff")}
    assert len(transport.asked) == 1003
    assert access_reads.BUDGET == 4_210
    from brain.connectors.confluence import connector as module

    pages = _tree(4)
    monkeypatch.setattr(module, "BUDGET", 4)
    with pytest.raises(PermissionUnknown):
        await _evidence(_site(*pages), "1004")
    monkeypatch.setattr(module, "BUDGET", 6)
    found, transport = await _evidence(_site(*pages), "1004")
    assert len(transport.asked) == 6
    assert values(found) == {group("staff")}


async def test_memberships_read_only_for_unsound_groups(caplog: pytest.LogCaptureFixture) -> None:
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(groups=["all", "team"])})
    site.groups = {"all": ["u1"], "team": ["u1", "u2"], "staff": ["u1"]}
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(groups=["staff", "all"]), False, NOW)},
        active={"u1": True, "u2": True},
    )
    found, transport = await _evidence(site, "1001", reads)
    assert _member_urls(transport) == ["staff", "team"]
    assert values(found) == {group("all"), user("u1")}
    # a listing cut short by paging is incomplete: u2 joins staff only after the cut
    cut = [
        Exchange(
            "GET",
            api("group", "staff", "member", query=[("start", str(n)), ("limit", "200")]),
            200,
            JSON,
            json.dumps(
                {
                    "results": [{"type": "known", "userKey": "u1" if n == 0 else f"x{n}"}],
                    "start": n,
                    "limit": 200,
                    "size": 1,
                    "_links": {"next": "/more"},
                }
            ).encode(),
            (),
            1,
        )
        for n in range(60)
    ]
    transport = serve(site, *cut)
    with caplog.at_level(logging.DEBUG, logger="brain.connectors.confluence"):
        found = await connector(reads).permissions(source(transport, "ALPHA"), ItemRef("1001", "x"))
    asked = [u for u in transport.urls_asked() if "/group/staff/" in u]
    assert len(asked) == 50
    assert values(found) == {group("all"), user("u1")}
    record = [r for r in caplog.records if r.getMessage() == "confluence permissions"][-1]
    assert record.levelno == logging.INFO
    assert dict(record.fields["reasons"]).get("listing_incomplete")  # type: ignore[attr-defined]


async def test_groups_past_the_bound_are_unknown(caplog: pytest.LogCaptureFixture) -> None:
    names = [f"g{n:02d}" for n in range(51)]
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(groups=names)})
    site.groups = {name: ["u1"] for name in names} | {"staff": ["u1"]}
    with caplog.at_level(logging.DEBUG, logger="brain.connectors.confluence"):
        found, transport = await _evidence(site, "1001")
    assert len(_member_urls(transport)) == 50
    assert "staff" not in _member_urls(transport)
    record = [r for r in caplog.records if r.getMessage() == "confluence permissions"][-1]
    assert dict(record.fields["reasons"]).get("membership_unknown")  # type: ignore[attr-defined]
    # staff (the space level) is past the bound, so u1 cannot be shown to hold it
    assert values(found) == set()


async def test_user_states_passed_both_ways(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[AccessInput] = []
    real = map_access

    def spy(value: AccessInput) -> Any:
        seen.append(value)
        return real(value)

    monkeypatch.setattr(access_reads, "map_access", spy)
    given: list[Any] = []

    class Recording(Reads):
        async def user_states(self, source: Any, user_keys: Any) -> Any:
            states = await super().user_states(source, user_keys)
            given.extend(states)
            return states

    reads = Recording(
        spaces={"ALPHA": SpaceGrants(grants(users=["u1", "u2"]), False, NOW)},
        active={"u1": True, "u2": False},
    )
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(users=["u1", "u2"])})
    found, _ = await _evidence(site, "1001", reads)
    assert values(found) == {user("u1")}
    (built,) = seen
    assert len(given) == 2
    assert len(built.user_states) == 2
    assert all(a is b for a, b in zip(built.user_states, given, strict=True))
    restriction_level = built.content.restriction
    assert type(restriction_level) is Grants
    assert {(u.key, u.active) for u in restriction_level.users} == {("u1", True), ("u2", False)}
    assert {(u.key, u.active) for u in built.space.grants.users} == {("u1", True), ("u2", False)}
    assert built.ancestors == ()


async def test_read_at_is_oldest_part() -> None:
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(users=["u1"])})
    old = NOW - timedelta(days=30)
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(users=["u1"]), False, NOW)},
        active={"u1": True},
        states_at=old,
    )
    found, _ = await _evidence(site, "1001", reads)
    assert values(found) == {user("u1")}
    assert found.read_at == old
    older = NOW - timedelta(days=40)
    reads.spaces["ALPHA"] = SpaceGrants(grants(users=["u1"]), False, older)
    found, _ = await _evidence(site, "1001", reads)
    assert found.read_at == older


async def test_clock_is_taken_before_each_read() -> None:
    """The clock reads the number of requests already sent: every read time is the value taken
    before that read, so the evidence carries the time before the first request."""
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(groups=["team"])})
    site.groups = {"team": ["u1"], "staff": ["u1"]}
    transport = serve(site)
    start = NOW - timedelta(hours=1)

    def clock() -> Any:
        return start + timedelta(seconds=len(transport.asked))

    reads = Reads(active={"u1": True})
    found = await connector(reads, clock).permissions(
        source(transport, "ALPHA"), ItemRef("1001", "x")
    )
    assert values(found) == {user("u1")}
    assert found.read_at == start


async def test_undocumented_reads_hide_everything() -> None:
    pages = _tree(2)
    att = attachment("att2001", pages[1])
    site = _site(*pages, att)
    for ident in ("1001", "1002", "att2001"):
        with pytest.raises(PermissionUnknown):
            await connector().permissions(source(serve(site), "ALPHA"), ItemRef(ident, "x"))
    # with grants but no user state, no user principal is ever emitted
    site.restrictions["1002"] = restriction(users=["u1", "u2"], groups=["team"])
    site.groups = {"team": ["u1"], "staff": ["u1", "u2"]}
    reads = Reads(spaces={"ALPHA": SpaceGrants(grants(users=["u1"], groups=["staff"]), False, NOW)})
    for ident in ("1002", "att2001"):
        found, _ = await _evidence(site, ident, reads)
        assert not any(v.startswith("confluence:user:") for v in values(found))
        assert all(v.startswith("confluence:") for v in values(found))


async def test_duplicate_read_key_is_unknown() -> None:
    """One restriction object with two ``read`` keys never gives the second key's entries."""
    first = restriction(users=["u1"])["read"]
    second = restriction(users=["u2"])["read"]
    raw = (
        '{"read": ' + json.dumps(first) + ', "read": ' + json.dumps(second) + ', "_links": {}}'
    ).encode()
    item = page("1001", "ALPHA")
    site = _site(item)
    rule = Exchange("GET", _restriction_url("1001"), 200, JSON, raw, (), 10)
    transport = serve(site, rule)
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(users=["u1", "u2"]), False, NOW)},
        active={"u1": True, "u2": True},
    )
    with pytest.raises(PermissionUnknown):
        await connector(reads).permissions(source(transport, "ALPHA"), ItemRef("1001", "x"))


async def test_user_bound_narrows() -> None:
    """2,001 users: the first 2,000 user keys in sorted order are asked, the last gets no user
    principal, and the call does not raise."""
    keys = [f"u{n:04d}" for n in range(2001)]
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(users=keys)})
    site.restrictions["1001"]["read"]["restrictions"]["user"]["limit"] = 5000
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(users=keys), False, NOW)},
        active=dict.fromkeys(keys, True),
    )
    found, _ = await _evidence(site, "1001", reads)
    (asked,) = [c for c in reads.calls if c[0] == "states"]
    assert asked[1] == tuple(sorted(keys)[:2000])
    assert user("u2000") not in values(found)
    assert user("u1999") in values(found)
    assert len(values(found)) == 2000


@pytest.mark.parametrize(
    "member", [{"type": "known"}, {"type": "known", "userKey": ""}, {"type": "known", "userKey": 7}]
)
async def test_member_without_key_leaves_listing_incomplete(
    member: Json, caplog: pytest.LogCaptureFixture
) -> None:
    """A member entry with no usable ``userKey`` makes its group's listing incomplete."""
    item = page("1001", "ALPHA")
    site = _site(item, restrictions={"1001": restriction(groups=["all", "team"])})
    site.groups = {"all": ["u1"], "team": ["u1", "u2"]}
    reads = Reads(
        spaces={"ALPHA": SpaceGrants(grants(groups=["staff", "all"]), False, NOW)},
        active={"u1": True, "u2": True},
    )
    listing = Exchange(
        "GET",
        api("group", "staff", "member", query=[("start", "0"), ("limit", "200")]),
        200,
        JSON,
        json.dumps(
            {
                "results": [{"type": "known", "userKey": "u1"}, member],
                "start": 0,
                "limit": 200,
                "size": 2,
                "_links": {},
            }
        ).encode(),
    )
    transport = serve(site, listing)
    with caplog.at_level(logging.DEBUG, logger="brain.connectors.confluence"):
        found = await connector(reads).permissions(source(transport, "ALPHA"), ItemRef("1001", "x"))
    assert values(found) == {group("all"), user("u1")}
    record = [r for r in caplog.records if r.getMessage() == "confluence permissions"][-1]
    assert record.levelno == logging.INFO
    assert dict(record.fields["reasons"]).get("listing_incomplete")  # type: ignore[attr-defined]


class _Raising(Reads):
    """``PermissionReads`` that raise what an implementation must never pass through."""

    def __init__(self, error: Exception, where: str) -> None:
        super().__init__(active={"u1": True})
        self.error = error
        self.where = where

    async def space_grants(self, client: Any, source: Any, space_key: str) -> SpaceGrants:
        if self.where == "space":
            raise self.error
        return await super().space_grants(client, source, space_key)

    async def user_states(self, source: Any, user_keys: Any) -> Any:
        if self.where == "states":
            raise self.error
        return await super().user_states(source, user_keys)


@pytest.mark.parametrize("where", ["space", "states"])
@pytest.mark.parametrize(
    "error",
    [ItemGone("x"), ItemDenied("x"), ItemTooLarge("x"), RuntimeError("x"), KeyError("x")],
    ids=lambda e: type(e).__name__,
)
async def test_permission_reads_failures_are_unknown(error: Exception, where: str) -> None:
    """``ItemGone`` and ``ItemDenied`` come only from the item's own read: anything a
    ``PermissionReads`` raises is ``PermissionUnknown``, unchained."""
    site = _site(page("1001", "ALPHA"), restrictions={"1001": restriction(users=["u1"])})
    with pytest.raises(PermissionUnknown) as raised:
        await connector(_Raising(error, where)).permissions(
            source(serve(site), "ALPHA"), ItemRef("1001", "x")
        )
    assert type(raised.value) is PermissionUnknown
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


@pytest.mark.parametrize(
    "error", [RuntimeError("x"), KeyError("x"), ValueError("x"), AssertionError("x")]
)
async def test_unexpected_errors_are_unknown(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The connector's catch-all turns any other exception into ``PermissionUnknown``."""

    async def broken(*args: object) -> object:
        raise error

    monkeypatch.setattr(access_reads, "permissions", broken)
    with pytest.raises(PermissionUnknown) as raised:
        await connector(Reads()).permissions(
            source(serve(_site(page("1001", "ALPHA"))), "ALPHA"), ItemRef("1001", "x")
        )
    assert type(raised.value) is PermissionUnknown
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None


async def test_ancestor_in_another_space_is_unknown() -> None:
    pages = _tree(2)
    pages[1]["ancestors"][0]["space"] = {"key": "BETA"}
    with pytest.raises(PermissionUnknown):
        await _evidence(_site(*pages), "1002")
    pages[1]["ancestors"][0]["space"] = {"key": "ALPHA"}
    found, _ = await _evidence(_site(*pages), "1002")
    assert values(found) == {group("staff")}
    att = attachment("att2001", pages[1])
    pages[1]["ancestors"][0]["space"] = {"key": "BETA"}
    with pytest.raises(PermissionUnknown):
        await _evidence(_site(*pages, att), "att2001")
