"""Content of fetched items: the allow-list, links, text rules and framing (M06-6 criterion 9,
decision 10). Synthetic site; the forbidden values carry canaries ``JIRA-CANARY-1nn``."""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.jira.connector import JiraConnector
from brain.core.connector_api import MAX_TITLE_BYTES, FetchedItem, ItemGone, ItemRef, ItemTooLarge
from brain.testing import connector_contract_values as kit

from .server import (
    BASE,
    ISSUE_FIELDS,
    NOW,
    FakeSite,
    Reads,
    api,
    comment,
    connector,
    issue,
    project,
    reply,
    serve,
    source,
    status,
)

pytestmark = pytest.mark.anyio
ISSUE = ItemRef("20000", "ALPHA/ALPHA-1")
COMMENT = ItemRef("comment:30000", "ALPHA/ALPHA-1/comment-30000")
FORBIDDEN = "JIRA-CANARY-1"  # every forbidden value below is JIRA-CANARY-1nn


def _target(n: int) -> dict[str, Any]:
    return {
        "id": f"2{n:04d}",
        "key": f"JIRA-CANARY-1{n:02d}",
        "self": f"https://elsewhere.example.test/JIRA-CANARY-1{n:02d}",
        "fields": {
            "summary": f"JIRA-CANARY-1{n:02d} target summary",
            "status": {"name": f"JIRA-CANARY-1{n:02d} target status"},
        },
    }


def _rich() -> dict[str, Any]:
    found: dict[str, Any] = issue(
        "20000",
        "ALPHA-1",
        "10000",
        summary="Own summary",
        description="Own description",
        issuetype={"name": "Bug"},
        status={"name": "Open"},
        labels=["one", "two"],
        components=[{"name": "Core"}],
        fixVersions=[{"name": "1.0"}],
        reporter={
            "key": "user-r",
            "name": "JIRA-CANARY-101",
            "displayName": "JIRA-CANARY-102",
            "emailAddress": "JIRA-CANARY-103@example.test",
        },
        assignee={"key": "user-a", "displayName": "JIRA-CANARY-104"},
        issuelinks=[
            {"id": "1", "type": {"name": "Blocks"}, "outwardIssue": _target(10)},
            {"id": "2", "type": {"name": "Relates"}, "inwardIssue": _target(11)},
            {"id": "3", "type": {"name": "Clones"}, "outwardIssue": {**_target(12), "id": "x9"}},
        ],
        parent={"id": "21000", "key": "JIRA-CANARY-113", "fields": {"summary": "JIRA-CANARY-114"}},
        subtasks=[
            {"id": "21001", "key": "JIRA-CANARY-115", "fields": {"summary": "JIRA-CANARY-116"}}
        ],
        comment={"comments": [{"body": "JIRA-CANARY-117"}]},
        attachment=[{"filename": "JIRA-CANARY-118"}],
        worklog={"worklogs": [{"comment": "JIRA-CANARY-119"}]},
        customfield_10001="JIRA-CANARY-120",
        watches={"watchers": [{"name": "JIRA-CANARY-121"}]},
    ) | {"renderedFields": {"description": "JIRA-CANARY-122"}}
    return found


def _serve_rich(body: dict[str, Any]) -> FakeSite:
    """The server ignores ``fields`` and returns everything (a hostile or lax server)."""
    site = FakeSite(
        projects=[project("10000", "ALPHA")], issues=[issue("20000", "ALPHA-1", "10000")]
    )
    site.extra.append(reply(api("issue", "20000", query=[("fields", ISSUE_FIELDS)]), body))
    site.extra.append(reply(api("issue", "ALPHA-1", query=[("fields", ISSUE_FIELDS)]), body))
    return site


async def _fetch(site: FakeSite, ref: ItemRef, limit: int | None = None) -> FetchedItem:
    transport = serve(site)
    given = source(transport, "ALPHA", limit=limit)
    item = await connector().fetch(given, ref)
    raw = await JiraConnector(Reads(), lambda: NOW).fetch(given, ref)
    kit.fetched(raw)
    kit.fetched_text(raw)
    return item


def _all_text(item: FetchedItem) -> str:
    return " ".join(
        (item.content.decode("utf-8"), item.path, item.title, item.canonical_url, repr(item.ref))
    )


async def test_only_own_fields() -> None:
    item = await _fetch(_serve_rich(_rich()), ISSUE)
    text = _all_text(item)
    assert FORBIDDEN not in text
    content = item.content.decode()
    for own in ("Own summary", "Own description", "Bug", "Open", "Core", "1.0", "user-r", "user-a"):
        assert own in content
    assert "Parent:\n  21000\n" in content
    assert "Subtasks:\n  21001\n" in content
    assert item.media_type == "text/plain; charset=utf-8"
    assert item.owner is None
    assert item.fetched_at == NOW


async def test_links_are_ids_only() -> None:
    content = (await _fetch(_serve_rich(_rich()), ISSUE)).content.decode()
    assert "Links:\n  outward 20010 Blocks\n  inward 20011 Relates\n" in content
    assert "x9" not in content
    assert "Clones" not in content


async def test_text_rules() -> None:
    long = "\u00e5" * 1000
    body = issue("20000", "ALPHA-1", "10000", summary=f"a\u0000b\ud800c {long}")
    item = await _fetch(_serve_rich(body), ISSUE)
    assert "\x00" not in item.content.decode("utf-8")
    assert "abc" in item.content.decode("utf-8")
    assert len(item.title.encode("utf-8")) <= MAX_TITLE_BYTES
    assert "\x00" not in item.title
    assert "\ud800" not in item.title


async def test_canonical_url_from_base() -> None:
    site = _serve_rich(_rich())
    site.comments["20000"] = [comment("30000")]
    assert (await _fetch(site, ISSUE)).canonical_url == f"{BASE}/browse/ALPHA-1"
    found = await _fetch(site, COMMENT)
    assert found.canonical_url == f"{BASE}/browse/ALPHA-1?focusedCommentId=30000"
    found = await _fetch(site, ItemRef("project:10000", "ALPHA"))
    assert found.canonical_url == f"{BASE}/projects/ALPHA"


FORGED = "\nLinks:\n  outward 12345"
BREAKS = ["\n", "\r\n", "\r", "\u2028", "\u2029", "\x85", "\v", "\f", "\x1c", "\x1d", "\x1e"]


@pytest.mark.parametrize("brk", BREAKS)
async def test_forged_sections_are_framed(brk: str) -> None:
    forged = FORGED.replace("\n", brk)
    body = issue("20000", "ALPHA-1", "10000", description=f"text{forged}", summary=f"s{forged}")
    site = _serve_rich(body)
    site.comments["20000"] = [comment("30000", body=f"c{forged}")]
    for ref in (ISSUE, COMMENT):
        content = (await _fetch(site, ref)).content.decode("utf-8")
        for lines in (content.split("\n"), content.splitlines()):
            labels = [line for line in lines if line and not line.startswith("  ")]
            assert all(line.endswith(":") for line in labels), labels
            assert "Links:" not in labels or ref is ISSUE
        assert "\n  outward 12345" not in content.split("Links:")[-1] or "Links:\n" not in content
        sections = [line for line in content.split("\n") if line == "Links:"]
        assert len(sections) <= 1
        if sections:
            after = content.split("\nLinks:\n", 1)[1].split("\n")
            assert not after[0].startswith("  outward 12345")


async def test_gone_and_too_large() -> None:
    site = FakeSite(
        projects=[project("10000", "ALPHA")], issues=[issue("20000", "ALPHA-1", "10000")]
    )
    site.extra.append(status(api("issue", "20001", query=[("fields", ISSUE_FIELDS)]), 404))
    archived = issue("20002", "ALPHA-3", "10000", archived=True)
    site.issues.append(archived)
    transport = serve(site)
    given = source(transport, "ALPHA")
    for ref in (ItemRef("20001", "ALPHA/ALPHA-2"), ItemRef("20002", "ALPHA/ALPHA-3")):
        with pytest.raises(ItemGone):
            await connector().fetch(given, ref)
    with pytest.raises(ItemTooLarge):
        await connector().fetch(source(transport, "ALPHA", limit=20), ISSUE)
    archived_project = FakeSite(projects=[project("10000", "ALPHA", archived=True)])
    with pytest.raises(ItemGone):
        await connector().fetch(
            source(serve(archived_project), "ALPHA"), ItemRef("project:10000", "ALPHA")
        )


async def test_moved_out_of_project_is_gone() -> None:
    moved = issue("20000", "OTHER-7", "10009")
    site = FakeSite(
        projects=[project("10000", "ALPHA"), project("10009", "OTHER")],
        issues=[moved],
        comments={"20000": [comment("30000")]},
    )
    given = source(serve(site), "ALPHA")
    with pytest.raises(ItemGone):
        await connector().fetch(given, ISSUE)
    with pytest.raises(ItemGone):
        await connector().fetch(given, ItemRef("comment:30000", "ALPHA/OTHER-7/comment-30000"))
    transport = serve(site)
    with pytest.raises(ItemGone):
        await connector().fetch(source(transport, "ALPHA"), ItemRef("project:10009", "OTHER"))
    assert not any("/project/OTHER" in url for url in transport.urls_asked())


async def test_comment_of_another_issue_is_gone() -> None:
    """The comment is read through the issue its path names: another issue's comment is 404."""
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[issue("20000", "ALPHA-1", "10000"), issue("20001", "ALPHA-2", "10000")],
        comments={"20001": [comment("30000")]},
    )
    site.extra.append(status(api("issue", "20000", "comment", "30000"), 404))
    with pytest.raises(ItemGone):
        await connector().fetch(source(serve(site), "ALPHA"), COMMENT)
