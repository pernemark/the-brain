"""``discover`` and ``changes`` (M06-6 criteria 7 and 8). Synthetic site under ``example.test``."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any

import pytest

from brain.connectors.jira.connector import JiraConnector
from brain.connectors.jira.errors import JiraConfigError, JiraError
from brain.core.connector_api import Checkpoint, Discovery, Source
from brain.testing import connector_contract_values as kit
from brain.testing.fake_fetch import Exchange

from .server import (
    ISSUE_FIELDS,
    NOW,
    FakeSite,
    IndexedTransport,
    Reads,
    api,
    comment,
    comment_page,
    connector,
    discover_jql,
    issue,
    project,
    search_page,
    serve,
    source,
    status,
)

pytestmark = pytest.mark.anyio
Json = Any


def _issues(n: int, pid: str = "10000", key: str = "ALPHA", first: int = 20000) -> list[Json]:
    return [issue(str(first + i), f"{key}-{i + 1}", pid) for i in range(n)]


def _ids(found: Any) -> list[str]:
    return [entry.ref.external_id for entry in found.items]


async def _check(given: Source) -> Discovery:
    """The contract kit's value checks on the connector's own result (not the checked copy)."""
    found = await JiraConnector(Reads(), lambda: NOW).discover(given)
    kit.discovery(found)
    kit.discovery_text(found)
    return found


def _searches(transport: Any) -> list[str]:
    return [url for url in transport.urls_asked() if "/rest/api/2/search?" in url]


def _starts(transport: Any) -> list[int]:
    return [int(url.split("startAt=")[1].split("&")[0]) for url in _searches(transport)]


# discover ---------------------------------------------------------------------------------------


async def test_discover_lists_everything_across_pages() -> None:
    alpha = _issues(120)
    beta = _issues(3, "10001", "BETA", 40000)
    many = [comment(str(50000 + n)) for n in range(130)]
    site = FakeSite(
        projects=[project("10000", "ALPHA"), project("10001", "BETA", projectTypeKey="business")],
        issues=[*alpha, *beta],
        comments={"20000": many, "20001": [comment("31000")], "40000": [comment("31001")]},
    )
    transport = serve(site)
    given = source(transport, "ALPHA", "BETA")
    found = await connector().discover(given)
    ids = _ids(found)
    assert len(ids) == len(set(ids)) == 2 + 123 + 132
    assert {c.external_id for c in found.collections} == {"ALPHA", "BETA"}
    by_id = {entry.ref.external_id: entry for entry in found.items}
    assert by_id["comment:50129"].collection_id == "ALPHA"
    assert by_id["comment:50129"].ref.path == "ALPHA/ALPHA-1/comment-50129"
    assert by_id["40000"].collection_id == "BETA"
    assert all(entry.status == "available" for entry in found.items)
    assert all((entry.ref.source_revision or "").startswith("sha256:") for entry in found.items)
    assert _starts(transport) == [0, 50, 100, 0]
    await _check(given)


def _never_partial_cases() -> dict[str, tuple[FakeSite, list[Exchange]]]:
    jql = discover_jql("10000")
    issues = _issues(120)
    base = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    return {
        "isLast not a bool": (base, [search_page(jql, 50, issues[50:100], 120, isLast="no")]),
        "neither total nor isLast": (base, [search_page(jql, 50, issues[50:100], "absent")]),
        "error mid-listing": (base, [status(_search_url(jql, 50), 500)]),
        "404 project": (base, [status(api("project", "ALPHA"), 404)]),
        "archived project": (
            FakeSite(projects=[project("10000", "ALPHA", archived=True)], issues=issues),
            [],
        ),
        "service_desk project": (
            FakeSite(
                projects=[project("10000", "ALPHA", projectTypeKey="service_desk")], issues=issues
            ),
            [],
        ),
        "archived flag absent": (
            FakeSite(projects=[_without(project("10000", "ALPHA"), "archived")], issues=issues),
            [],
        ),
    }


def _without(body: Json, key: str) -> Json:
    return {k: v for k, v in body.items() if k != key}


def _search_url(jql: str, start: int) -> str:
    query = [("jql", jql), ("fields", ISSUE_FIELDS), ("startAt", str(start))]
    return api("search", query=[*query, ("maxResults", "50")])


@pytest.mark.parametrize("name", sorted(_never_partial_cases()))
async def test_discover_never_partial(name: str) -> None:
    site, extra = _never_partial_cases()[name]
    transport = serve(site, *extra)
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    assert all(start <= 50 for start in _starts(transport)), name


async def test_discover_never_partial_past_the_entry_bound() -> None:
    """100,001 entries raise; the server returns 1,000 per page (it may ignore ``maxResults``)."""
    jql = discover_jql("10000")
    tiny = [{"id": str(10**6 + n), "fields": {"project": {"id": "10000"}}} for n in range(1000)]
    pages = [
        search_page(jql, start, tiny, total=100_001, times=1) for start in range(0, 101_000, 1000)
    ]
    transport = IndexedTransport(
        [*pages, *FakeSite(projects=[project("10000", "ALPHA")]).exchanges()]
    )
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    assert max(_starts(transport)) == 100_000


async def test_bad_ids_are_skipped_with_reason() -> None:
    good = issue("20000", "ALPHA-1", "10000")
    bad = [
        issue("1\n", "ALPHA-2", "10000"),
        issue("\u0661\u0662", "ALPHA-3", "10000"),
        issue("1" * 20, "ALPHA-4", "10000"),
        issue("20004", "", "10000"),
    ]
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[good, *bad],
        comments={"20000": [comment("30000"), comment("3x"), comment("\u0663")]},
    )
    given = source(serve(site), "ALPHA")
    found = await connector().discover(given)
    await _check(given)
    skipped = [e for e in found.items if e.status == "skipped"]
    assert sorted(str(e.reason) for e in skipped) == ["invalid_id"] * 5 + ["invalid_key"]
    assert all(e.ref.external_id.startswith("invalid:") for e in skipped)
    assert {"project:10000", "20000", "comment:30000"} <= set(_ids(found))


async def test_shifting_issues_restart_then_raise() -> None:
    jql = discover_jql("10000")
    issues = _issues(60)
    falls = [
        search_page(jql, 0, issues[:50], total=60, times=1),
        search_page(jql, 50, issues[50:55], total=55, times=1),
        search_page(jql, 0, issues[:50], total=60, times=1),
        search_page(jql, 50, issues[50:55], total=55, times=1),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *falls)
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport) == [0, 50, 0, 50]


async def test_one_restart_per_listing() -> None:
    """A fall of ``total`` restarts; a count mismatch next raises (one restart in total)."""
    jql = discover_jql("10000")
    issues = _issues(60)
    pages = [
        search_page(jql, 0, issues[:50], total=60, times=1),
        search_page(jql, 50, issues[50:55], total=55, times=1),  # the total falls: restart
        search_page(jql, 0, issues[:50], total=55, times=1),
        search_page(jql, 50, issues[45:50], total=55, times=1),  # 50 distinct ids, not 55
        # A clean third pass, never asked: the second trigger (another rule) already raised.
        search_page(jql, 0, issues[:50], total=55, times=1),
        search_page(jql, 50, issues[50:55], total=55, times=1),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    with pytest.raises(JiraError) as raised:
        await connector().discover(source(transport, "ALPHA"))
    assert raised.value.reason == "listing"
    assert _starts(transport) == [0, 50, 0, 50]


async def test_count_covers_every_result_read() -> None:
    """An issue of another project and one with a malformed id count: no restart."""
    issues = [
        issue("20000", "ALPHA-1", "10000"),
        issue("20001", "OTHER-1", "10009"),
        issue("x1", "ALPHA-3", "10000"),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues[:1])
    transport = serve(site, search_page(discover_jql("10000"), 0, issues, isLast=True))
    found = await connector().discover(source(transport, "ALPHA"))
    assert _starts(transport) == [0]
    assert "20001" not in _ids(found)
    assert [e.reason for e in found.items if e.status == "skipped"] == ["invalid_id"]


async def test_issue_moved_in_is_listed_once() -> None:
    jql = discover_jql("10000")
    issues = _issues(3)
    moved = issue("19999", "ALPHA-0", "10000")
    pages = [
        search_page(jql, 0, issues[:2], total=3, size=50, times=1),
        search_page(jql, 2, [issues[1], issues[2]], total=4, times=1),
        search_page(jql, 0, [moved, *issues], total=4, times=1),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=[moved, *issues])
    transport = serve(site, *pages)
    given = source(transport, "ALPHA")
    found = await connector().discover(given)
    assert sorted(i for i in _ids(found) if i.isdigit()) == ["19999", "20000", "20001", "20002"]


async def test_no_response_value_in_jql() -> None:
    issues = _issues(70)
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    jql = _changes_jql()
    transport = serve(site, search_page(jql, 0, issues[:50], 70))
    checked = connector()
    await checked.discover(source(transport, "ALPHA"))
    await checked.changes(source(transport, "ALPHA"), None)
    jqls = {url.split("jql=")[1].split("&")[0] for url in _searches(transport)}
    assert jqls == {
        "project%20%3D%2010000%20ORDER%20BY%20created%20ASC%2C%20key%20ASC",
        "project%20in%20%2810000%29%20ORDER%20BY%20updated%20ASC%2C%20key%20ASC",
    }


async def test_discover_comment_bound() -> None:
    site, extra = _bounded()
    transport = serve(site, *extra)
    found = await connector().discover(source(transport, "ALPHA"))
    ids = _ids(found)
    assert {"20000", "20001", "20002"} <= set(ids)
    assert [i for i in ids if i.startswith("comment:")] == ["comment:30000"]
    comments = [u for u in transport.urls_asked() if "/comment?" in u]
    assert all("maxResults=100" in url for url in comments)


# changes ----------------------------------------------------------------------------------------


def _bounded() -> tuple[FakeSite, list[Exchange]]:
    """Issue 20000 has 10,001 comments; issue 20001 returns one comment per page past 200
    requests; issue 20002 has one comment."""
    issues = _issues(3)
    extra = [comment_page("20000", 0, [comment("39000")], total=10_001)]
    extra += [comment_page("20001", n, [comment(str(60000 + n))], total=500) for n in range(201)]
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=issues,
        comments={"20002": [comment("30000")]},
    )
    return site, extra


def _state(batch: Any) -> dict[str, Any]:
    state: dict[str, Any] = json.loads(batch.next_checkpoint.value)
    assert set(state) == {"since", "pass_start", "start"}
    return state


def _changes_jql(since: str | None = None) -> str:
    where = "project in (10000)"
    if since is not None:
        where += f' AND updated >= "{since}"'
    return where + " ORDER BY updated ASC, key ASC"


async def test_changes_first_pass_and_paging() -> None:
    issues = _issues(120)
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    jql = _changes_jql()
    pages = [
        search_page(jql, 0, issues[:50], 120),
        search_page(jql, 50, issues[50:100], 120),
        search_page(jql, 100, issues[100:], 120),
    ]
    transport = serve(site, *pages)
    given = source(transport, "ALPHA")
    checked = connector()
    first = await checked.changes(given, None)
    kit.change_batch(await JiraConnector(Reads(), lambda: NOW).changes(given, None))
    assert not first.complete
    assert _state(first)["start"] == 50
    assert _state(first)["since"] is None
    second = await checked.changes(given, first.next_checkpoint)
    assert not second.complete
    assert _state(second)["start"] == 100
    third = await checked.changes(given, second.next_checkpoint)
    assert third.complete
    assert _state(third)["start"] == 0
    assert _starts(transport) == [0, 0, 50, 100]  # the kit's own first call, then the pass
    keys = [c.external_id for b in (first, second, third) for c in b.changes]
    assert len(keys) == len(set(keys)) == 120


async def test_next_since_overlaps_36_hours() -> None:
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=_issues(2))
    later = NOW + timedelta(days=2)
    since = (NOW - timedelta(hours=36)).strftime("%Y-%m-%d %H:%M")
    transport = serve(site, search_page(_changes_jql(), 0, _issues(2)))
    transport.exchanges.append(search_page(_changes_jql(since), 0, []))
    given = source(transport, "ALPHA")
    first = await connector(Reads(), lambda: NOW).changes(given, None)
    assert first.complete
    state = _state(first)
    assert state["since"] == since
    assert state["start"] == 0
    second = await connector(Reads(), lambda: later).changes(given, first.next_checkpoint)
    assert second.complete
    assert _state(second)["since"] == since  # the second pass started when the first ended
    assert _state(second)["pass_start"] == later.isoformat()
    assert f"%22{since[:10]}%20{since[11:13]}%3A{since[14:]}%22" in _searches(transport)[-1]


async def test_replay_gives_same_keys() -> None:
    one = issue("20000", "ALPHA-1", "10000")
    edited = issue("20000", "ALPHA-1", "10000", summary="JIRA-CANARY-70 edited")
    newer = issue("20000", "ALPHA-1", "10000", updated="2026-02-02T10:00:00.000+0000")
    keys = []
    for body in (one, one, edited, newer):
        site = FakeSite(projects=[project("10000", "ALPHA")], issues=[body])
        transport = serve(site, search_page(_changes_jql(), 0, [body]))
        batch = await connector().changes(source(transport, "ALPHA"), None)
        keys.append(next(c.change_key for c in batch.changes if c.external_id == "20000"))
    assert keys[0] == keys[1]
    assert len({keys[0], keys[2], keys[3]}) == 3
    assert keys[0].startswith("20000:2026-02-01T10:00:00.000+0000:")


async def test_comment_changes_follow_issue() -> None:
    issues = _issues(1)
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=issues,
        comments={"20000": [comment("30000"), comment("30001")]},
    )
    transport = serve(site, search_page(_changes_jql(), 0, issues))
    batch = await connector().changes(source(transport, "ALPHA"), None)
    assert [c.external_id for c in batch.changes] == ["20000", "comment:30000", "comment:30001"]
    assert {c.collection_id for c in batch.changes} == {"ALPHA"}


async def test_collection_ids_agree_with_discover() -> None:
    issues = [issue("20000", "A_B-1", "10000")]
    site = FakeSite(
        projects=[project("10000", "A_B")], issues=issues, comments={"20000": [comment("30000")]}
    )
    transport = serve(site, search_page(_changes_jql(), 0, issues))
    given = source(transport, "A_B")
    found = await connector().discover(given)
    batch = await connector().changes(given, None)
    listed = {e.ref.external_id: e.collection_id for e in found.items}
    for change in batch.changes:
        assert change.collection_id == listed[change.external_id]
        assert change.path == next(
            e.ref.path for e in found.items if e.ref.external_id == change.external_id
        )


async def test_unconfigured_project_left_out() -> None:
    mine = issue("20000", "ALPHA-1", "10000")
    other = issue("20001", "OTHER-1", "10009")
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=[mine])
    transport = serve(site, search_page(_changes_jql(), 0, [mine, other]))
    batch = await connector().changes(source(transport, "ALPHA"), None)
    assert [c.external_id for c in batch.changes] == ["20000"]


async def test_changing_total_does_not_stop_a_pass() -> None:
    issues = _issues(110)
    jql = _changes_jql()
    pages = [
        search_page(jql, 0, issues[:50], 100),
        search_page(jql, 50, issues[50:100], 140),
        search_page(jql, 100, issues[100:], 110),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    given = source(transport, "ALPHA")
    checkpoint = None
    for _ in range(3):
        batch = await connector().changes(given, checkpoint)
        checkpoint = batch.next_checkpoint
    assert batch.complete
    # Comments in changes are listed without discover's count rules: a comment repeated within
    # one listing (1 distinct id against a total of 2) neither restarts nor raises.
    one = _issues(1)
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=one)
    repeated = comment_page("20000", 0, [comment("30000"), comment("30000")], 2)
    transport = serve(site, search_page(jql, 0, one), repeated)
    batch = await connector().changes(source(transport, "ALPHA"), None)
    assert [c.external_id for c in batch.changes] == ["20000", "comment:30000"]


async def test_search_400_keeps_checkpoint() -> None:
    issues = _issues(60)
    jql = _changes_jql()
    pages = [search_page(jql, 0, issues[:50], 60), status(_search_url(jql, 50), 400)]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    given = source(transport, "ALPHA")
    first = await connector().changes(given, None)
    for _ in range(2):
        with pytest.raises(JiraError):
            await connector().changes(given, first.next_checkpoint)
    assert _starts(transport) == [0, 50, 50]


async def test_comment_bound_advances(caplog: pytest.LogCaptureFixture) -> None:
    site, extra = _bounded()
    transport = serve(site, search_page(_changes_jql(), 0, site.issues), *extra)
    caplog.set_level(logging.INFO, logger="brain.connectors.jira")
    batch = await connector().changes(source(transport, "ALPHA"), None)
    assert batch.complete
    assert [c.external_id for c in batch.changes] == ["20000", "20001", "20002", "comment:30000"]
    fields = [getattr(r, "fields", {}) for r in caplog.records]
    assert any(f.get("comments_over_bound") == 2 for f in fields)
    asked = [u for u in transport.urls_asked() if "/issue/20001/comment?" in u]
    assert len(asked) == 200
    assert all("maxResults=100" in url for url in asked)
    # The pass is complete and the checkpoint advances past it all the same.
    assert _state(batch) == {
        "since": (NOW - timedelta(hours=36)).strftime("%Y-%m-%d %H:%M"),
        "pass_start": NOW.isoformat(),
        "start": 0,
    }


async def test_changes_budget() -> None:
    """51 issues on one page (the server ignores ``maxResults``), each paging one comment per
    request to the per-issue bound: 1 + 51 x 200 requests pass the budget of 10,100."""
    issues = _issues(51)
    exchanges = [search_page(_changes_jql(), 0, issues, 51)]
    for body in issues:
        iid = str(body["id"])
        exchanges += [comment_page(iid, n, [comment(str(n))], 500, times=1) for n in range(200)]
    exchanges += FakeSite(projects=[project("10000", "ALPHA")]).exchanges()
    transport = IndexedTransport(exchanges)
    with pytest.raises(JiraError):
        await connector().changes(source(transport, "ALPHA"), None)
    assert len(transport.sent) == 10_100 + 1  # the project read is outside the budget


async def test_checkpoint_fields() -> None:
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=_issues(1))
    transport = serve(site, search_page(_changes_jql(), 0, _issues(1)))
    batch = await connector(Reads(), lambda: NOW).changes(source(transport, "ALPHA"), None)
    state = _state(batch)
    assert state["pass_start"] == NOW.isoformat()
    assert type(state["start"]) is int


@pytest.mark.parametrize(
    "value",
    [
        '{"since":null,"pass_start":"2026-03-01T12:00:00+00:00","start":0,"x":1}',
        '{"since":null,"pass_start":"2026-03-01T12:00:00+00:00"}',
        '{"since":null,"pass_start":"2026-03-01T12:00:00+00:00","start":"0"}',
        '{"since":5,"pass_start":"2026-03-01T12:00:00+00:00","start":0}',
        '{"since":"2026-02-27 12:00 OR 1=1","pass_start":"2026-03-01T12:00:00+00:00","start":0}',
        '{"since":null,"pass_start":"2026-03-01T12:00:00+02:00","start":0}',
        '{"since":null,"pass_start":"2026-03-01T12:00:00+00:00","start":100001}',
        "not json",
    ],
)
async def test_malformed_checkpoint_raises(value: str) -> None:
    site = FakeSite(projects=[project("10000", "ALPHA")])
    transport = serve(site)
    with pytest.raises(JiraError) as caught:
        await connector().changes(source(transport, "ALPHA"), Checkpoint(value))
    assert type(caught.value) is not JiraConfigError
    assert transport.asked == []
