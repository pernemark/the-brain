"""Content (M06-12 criterion 8). Synthetic; every canary is invented."""

from __future__ import annotations

import pytest

from brain.core.connector_api import ItemGone, ItemRef, ItemTooLarge

from .site import BASE, Comment, Site, config, connector, small_site, source, transport

pytestmark = pytest.mark.anyio

ISSUE = ItemRef("20001", "ALPHA/ALPHA-1")
COMMENT = ItemRef("comment:30001", "ALPHA/ALPHA-1/comment-30001")


async def fetch(site: Site, ref: ItemRef, limit: int | None = None) -> tuple[str, str]:
    src = source(transport(site), config("ALPHA"), limit=limit)
    found = await connector().fetch(src, ref)
    return found.content.decode("utf-8"), found.canonical_url


def _rich() -> Site:
    site = small_site()
    site.issues["20001"].fields = {
        "summary": "CLOUD-CANARY-summary\nDescription:",
        "description": "text\r\nComment:\u2028Status:\x0bLinks:",
        "labels": ["a\nb"],
        "status": {"name": "Open", "description": "CLOUD-HIDDEN-status"},
        "reporter": {
            "accountId": "100000:reporter",
            "displayName": "CLOUD-HIDDEN-name",
            "emailAddress": "cloud-hidden@example.test",
        },
        "issuelinks": [
            {
                "type": {"name": "Blocks"},
                "outwardIssue": {
                    "id": "20002",
                    "key": "CLOUD-HIDDEN-9",
                    "fields": {"summary": "CLOUD-HIDDEN-linked"},
                },
            }
        ],
        "parent": {"id": "20003", "key": "CLOUD-HIDDEN-8"},
        "comment": {"comments": [{"body": "CLOUD-HIDDEN-embedded"}]},
        "attachment": [{"filename": "CLOUD-HIDDEN-file"}],
        "customfield_1": "CLOUD-HIDDEN-custom",
    }
    return site


async def test_an_issue_is_built_from_the_allow_list() -> None:
    text, url = await fetch(_rich(), ISSUE)
    assert url == f"{BASE}/browse/ALPHA-1"
    assert "CLOUD-HIDDEN" not in text
    assert "cloud-hidden@" not in text
    assert "100000:reporter" in text
    assert "outward 20002 Blocks" in text
    assert "Parent:\n  20003\n" in text
    labels = [line for line in text.splitlines() if not line.startswith("  ")]
    assert labels == [
        "Key:", "Summary:", "Type:", "Status:", "Priority:", "Resolution:", "Labels:",
        "Components:", "Fix versions:", "Created:", "Updated:", "Due:", "Reporter:",
        "Assignee:", "Parent:", "Subtasks:", "Links:", "Description:",
    ]  # fmt: skip


async def test_a_comment_and_a_project() -> None:
    site = small_site()
    site.issues["20001"].comments["30001"] = Comment(body="one\nBody:")
    text, url = await fetch(site, COMMENT)
    assert text.startswith("Author:\n  100000:author\n")
    assert "  Body:\n" in text
    assert "CLOUD-CANARY-author" not in text
    assert url.startswith(f"{BASE}/browse/ALPHA-1?")
    text, url = await fetch(site, ItemRef("project:10000", "ALPHA"))
    assert url == f"{BASE}/browse/ALPHA"
    assert "CLOUD-CANARY-project" in text
    assert "lead" not in text


async def test_too_large_and_gone() -> None:
    site = small_site()
    with pytest.raises(ItemTooLarge):
        await fetch(site, ISSUE, limit=10)
    del site.issues["20001"]
    with pytest.raises(ItemGone):
        await fetch(site, ISSUE)
    with pytest.raises(ItemGone):
        await fetch(site, COMMENT)


async def test_a_project_that_is_no_longer_configured_is_gone() -> None:
    site = small_site()
    with pytest.raises(ItemGone):
        await fetch(site, ItemRef("21001", "BETA/BETA-1"))
