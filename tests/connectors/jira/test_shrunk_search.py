"""A search of ``changes`` that holds no more issues than the stored offset (M06-25 criteria 2, 3
and 5). Synthetic site under ``example.test``."""

from __future__ import annotations

import json
from typing import Any

import pytest

from brain.connectors.jira.errors import JiraError
from brain.connectors.jira.paging_policy import shrunk
from brain.core.connector_api import Checkpoint

from .server import (
    ISSUE_FIELDS,
    NOW,
    FakeSite,
    api,
    comment,
    connector,
    issue,
    project,
    reply,
    search_page,
    serve,
    source,
)

pytestmark = pytest.mark.anyio
Json = Any

SINCE = "2026-02-20 08:00"
PASS_START = "2026-02-28T09:00:00+00:00"
JQL = f'project in (10000) AND updated >= "{SINCE}" ORDER BY updated ASC, key ASC'
NEXT_SINCE = "2026-02-26 21:00"  # 36 hours before PASS_START


def _issues(n: int) -> list[Json]:
    return [issue(str(20000 + i), f"ALPHA-{i + 1}", "10000") for i in range(n)]


def _checkpoint(start: int) -> Checkpoint:
    value = {"since": SINCE, "pass_start": PASS_START, "start": start}
    return Checkpoint(json.dumps(value, separators=(",", ":"), sort_keys=True))


def _state(batch: Any) -> dict[str, Any]:
    state: dict[str, Any] = json.loads(batch.next_checkpoint.value)
    return state


def _transport(*pages: Any, issues: list[Json] | None = None) -> Any:
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=issues or [],
        comments={"20000": [comment("30000")]},
    )
    return serve(site, *pages)


def _starts(transport: Any) -> list[int]:
    asked = [url for url in transport.urls_asked() if "/rest/api/2/search?" in url]
    return [int(url.split("startAt=")[1].split("&")[0]) for url in asked]


@pytest.mark.parametrize("last", [{}, {"isLast": True}], ids=["no-isLast", "isLast"])
@pytest.mark.parametrize("total", [21, 50, 0])
async def test_the_pass_starts_again(total: int, last: dict[str, bool]) -> None:
    issues = _issues(total)
    transport = _transport(
        search_page(JQL, 50, [], total, **last), search_page(JQL, 0, issues), issues=issues
    )
    batch = await connector().changes(source(transport, "ALPHA"), _checkpoint(50))
    assert _starts(transport) == [50, 0]
    assert batch.complete
    listed = [c.external_id for c in batch.changes if not c.external_id.startswith("comment:")]
    assert listed == [i["id"] for i in issues]
    assert _state(batch) == {"since": NEXT_SINCE, "pass_start": NOW.isoformat(), "start": 0}


async def test_a_restarted_pass_goes_on_by_offset() -> None:
    """The first page after the restart is not the last: the next offset counts from 0, and
    ``since`` and ``pass_start`` are the ones of the pass."""
    issues = _issues(80)
    transport = _transport(
        search_page(JQL, 100, [], 80), search_page(JQL, 0, issues[:50], 80), issues=issues
    )
    batch = await connector().changes(source(transport, "ALPHA"), _checkpoint(100))
    assert not batch.complete
    assert _state(batch) == {"since": SINCE, "pass_start": PASS_START, "start": 50}


def _raw(start: int, body: dict[str, Json]) -> Any:
    query = [("jql", JQL), ("fields", ISSUE_FIELDS), ("startAt", str(start))]
    return reply(api("search", query=[*query, ("maxResults", "50")]), body)


def _empty(**more: Json) -> dict[str, Json]:
    body: dict[str, Json] = {"startAt": 50, "maxResults": 50, "total": 21, "issues": []}
    body.update(more)
    return {k: v for k, v in body.items() if v != "absent"}


REFUSED = {
    "another startAt": _empty(startAt=0),
    "startAt as text": _empty(startAt="50"),
    "an issue in the list": _empty(issues=_issues(1)),
    "isLast false": _empty(isLast=False),
    "isLast not a boolean": _empty(isLast="true"),
    "total negative": _empty(total=-1),
    "total boolean": _empty(total=True),
    "total text": _empty(total="21"),
}


@pytest.mark.parametrize("name", sorted(REFUSED))
async def test_another_page_is_still_refused(name: str) -> None:
    # The page at 0 would be accepted: only the refusal at 50 keeps this red.
    transport = _transport(_raw(50, REFUSED[name]), search_page(JQL, 0, _issues(21)))
    with pytest.raises(JiraError):
        await connector().changes(source(transport, "ALPHA"), _checkpoint(50))
    assert _starts(transport) == [50], name


@pytest.mark.parametrize(
    "body",
    [_empty(total="absent"), _empty(total="absent", isLast=False)],
    ids=["no-total", "no-total-not-last"],
)
async def test_a_page_without_total_is_not_the_sign(body: dict[str, Json]) -> None:
    transport = _transport(_raw(50, body), search_page(JQL, 0, _issues(21)))
    with pytest.raises(JiraError):
        await connector().changes(source(transport, "ALPHA"), _checkpoint(50))
    assert _starts(transport) == [50]


async def test_offset_0_has_no_restart() -> None:
    transport = _transport(_raw(0, _empty(startAt=0)))
    with pytest.raises(JiraError):
        await connector().changes(source(transport, "ALPHA"), _checkpoint(0))
    assert _starts(transport) == [0]


def test_the_sign_needs_an_offset_above_0() -> None:
    assert not shrunk({"startAt": 0, "total": 0, "issues": []}, 0, "issues")
    assert shrunk({"startAt": 1, "total": 0, "issues": []}, 1, "issues")
    assert not shrunk({"startAt": 1, "total": 2, "issues": []}, 1, "issues")
    assert not shrunk({"startAt": 1, "total": 0}, 1, "issues")
    assert not shrunk([], 1, "issues")


AFTER_RESTART = {
    "total above the offset": search_page(JQL, 0, _issues(50), 51),
    "no total": search_page(JQL, 0, _issues(21), "absent", isLast=True),
    "shrunk again": search_page(JQL, 0, [], 21),
}


@pytest.mark.parametrize("name", sorted(AFTER_RESTART))
async def test_a_site_that_contradicts_itself_raises(name: str) -> None:
    transport = _transport(search_page(JQL, 50, [], 21), AFTER_RESTART[name], issues=_issues(50))
    given = source(transport, "ALPHA")
    checkpoint = _checkpoint(50)
    with pytest.raises(JiraError, match="malformed response"):
        await connector().changes(given, checkpoint)
    assert _starts(transport) == [50, 0], name


async def test_a_search_that_grew_again_is_read_on_from_the_offset() -> None:
    issues = _issues(60)
    once = search_page(JQL, 50, [], 21, times=1)
    transport = _transport(
        once,
        search_page(JQL, 0, issues[:50], 60),
        search_page(JQL, 50, issues[50:], 60),
        issues=issues,
    )
    given = source(transport, "ALPHA")
    with pytest.raises(JiraError):
        await connector().changes(given, _checkpoint(50))
    batch = await connector().changes(given, _checkpoint(50))
    assert batch.complete
    assert _starts(transport) == [50, 0, 50]


async def test_an_issue_read_again_keeps_its_change_key() -> None:
    """Criterion 5: the keys of the restarted pass are those of the first reading."""
    issues = _issues(3)
    first_jql = "project in (10000) ORDER BY updated ASC, key ASC"
    transport = _transport(search_page(first_jql, 0, issues), issues=issues)
    read = await connector().changes(source(transport, "ALPHA"), None)
    again = _transport(search_page(JQL, 50, [], 3), search_page(JQL, 0, issues), issues=issues)
    reread = await connector().changes(source(again, "ALPHA"), _checkpoint(50))
    assert {c.external_id: c.change_key for c in reread.changes} == {
        c.external_id: c.change_key for c in read.changes
    }
