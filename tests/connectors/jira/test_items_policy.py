"""Ids, paths, JQL and the per-result checks (M06-6 criteria 4 and 7, decision 4). Synthetic."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from brain.connectors.jira.errors import JiraError
from brain.connectors.jira.items_policy import (
    changes_jql,
    encoded,
    jql_date,
    jql_id,
    jql_string,
    numeric_id,
    parse_ref,
    segment,
    unsegment,
)
from brain.core.connector_api import ItemRef

from .server import (
    FakeSite,
    comment,
    comment_page,
    connector,
    discover_jql,
    issue,
    project,
    search_page,
    serve,
    source,
)

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "value",
    ["1\n", "\u0661\u0662", "1" * 20, "", " 1", "1 ", "+1", "-1", "1.0", "0x1", "\uff11", 12, None],
)
def test_ids_fullmatch_ascii(value: object) -> None:
    assert numeric_id(value) is None


def test_ids_accepted() -> None:
    assert numeric_id("0") == "0"
    assert numeric_id("9" * 19) == "9" * 19


def test_jql_values_are_escaped() -> None:
    assert jql_string('a"b\\c') == '"a\\"b\\\\c"'
    assert jql_id("00012") == "12"
    with pytest.raises(ValueError, match="not numeric"):
        jql_id("12 OR 1=1")
    since = jql_date(datetime(2026, 1, 2, 3, 4, tzinfo=UTC))
    assert since == "2026-01-02 03:04"
    assert changes_jql(("1", "2"), since) == (
        'project in (1, 2) AND updated >= "2026-01-02 03:04" ORDER BY updated ASC, key ASC'
    )
    assert discover_jql("10000") == "project = 10000 ORDER BY created ASC, key ASC"


def test_encoded_is_one_value() -> None:
    assert encoded("a/b?c#d&e=f%g h..\u00e5") == "a%2Fb%3Fc%23d%26e%3Df%25g%20h..%C3%A5"
    assert encoded("A-Z_a.z~0") == "A-Z_a.z~0"


@pytest.mark.parametrize("text", ["ALPHA-1", "a/b", "..", ".", " ", "%41", "a\\b", "\u00e5 \u00f8"])
def test_segments_round_trip(text: str) -> None:
    escaped = segment(text)
    assert "/" not in escaped
    assert escaped not in (".", "..")
    ItemRef("x", f"P/{escaped}")
    assert unsegment(escaped) == text


def test_refs() -> None:
    assert parse_ref("project:10000", "ALPHA") == ("project", "10000", None)
    assert parse_ref("20000", "ALPHA/ALPHA-1") == ("issue", "20000", None)
    assert parse_ref("comment:30000", "ALPHA/ALPHA-1/comment-30000") == (
        "comment",
        "30000",
        "ALPHA-1",
    )
    for bad in (
        ("comment:30000", None),
        ("comment:30000", "ALPHA/ALPHA-1"),
        ("comment:30000", "ALPHA/ALPHA-1/comment-30001"),
        ("comment:30000", "ALPHA/%2E/comment-30000"),
        ("comment:30000", "ALPHA/%FF/comment-30000"),
        ("invalid:issue:abc", "ALPHA/issue-invalid-abc"),
        ("project:x", "ALPHA"),
        ("2000\n", "ALPHA/ALPHA-1"),
    ):
        assert parse_ref(*bad) is None, bad


async def test_shifting_comments_restart_then_raise() -> None:
    issues = [issue("20000", "ALPHA-1", "10000")]
    comments = [comment(str(30000 + n)) for n in range(150)]
    falls = [
        comment_page("20000", 0, comments[:100], total=150, times=1),
        comment_page("20000", 100, comments[100:120], total=120, times=1),
        comment_page("20000", 0, comments[:100], total=150, times=1),
        comment_page("20000", 100, comments[100:120], total=120, times=1),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *falls)
    with pytest.raises(JiraError):
        await connector().discover(source(transport, "ALPHA"))
    asked = [u for u in transport.urls_asked() if "/comment?" in u]
    assert len(asked) == 4


async def test_shifting_comments_count_restarts() -> None:
    """A repeated comment id makes the distinct count fall short of ``total``: one restart."""
    issues = [issue("20000", "ALPHA-1", "10000")]
    comments = [comment(str(30000 + n)) for n in range(3)]
    pages = [
        comment_page("20000", 0, [comments[0], comments[0], comments[1]], total=3, times=1),
        comment_page("20000", 0, comments, total=3, times=1),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    found = await connector().discover(source(transport, "ALPHA"))
    listed = [e.ref.external_id for e in found.items if e.ref.external_id.startswith("comment:")]
    assert listed == ["comment:30000", "comment:30001", "comment:30002"]


async def test_growing_listings_are_accepted() -> None:
    jql = discover_jql("10000")
    issues = [issue(str(20000 + n), f"ALPHA-{n + 1}", "10000") for n in range(60)]
    comments = [comment(str(30000 + n)) for n in range(130)]
    pages = [
        search_page(jql, 0, issues[:50], total=55),
        search_page(jql, 50, issues[50:], total=60),
        comment_page("20000", 0, comments[:100], total=110),
        comment_page("20000", 100, comments[100:], total=130),
    ]
    site = FakeSite(projects=[project("10000", "ALPHA")], issues=issues)
    transport = serve(site, *pages)
    found = await connector().discover(source(transport, "ALPHA"))
    ids = [e.ref.external_id for e in found.items]
    assert len(ids) == 1 + 60 + 130
    assert len([u for u in transport.urls_asked() if "/search?" in u]) == 2


async def test_discover_checks_each_result() -> None:
    """An issue of another project is left out; comments belong to the issue whose resource
    listed them, whatever their own fields say."""
    mine = issue("20000", "ALPHA-1", "10000")
    other = issue("20001", "OTHER-1", "10009")
    stray = comment("30001", issueId="20001", self="https://jira.example.test/other")
    site = FakeSite(
        projects=[project("10000", "ALPHA")],
        issues=[mine],
        comments={"20000": [comment("30000"), stray]},
    )
    transport = serve(site, search_page(discover_jql("10000"), 0, [mine, other]))
    found = await connector().discover(source(transport, "ALPHA"))
    by_id = {e.ref.external_id: e for e in found.items}
    assert "20001" not in by_id
    assert by_id["comment:30001"].ref.path == "ALPHA/ALPHA-1/comment-30001"
    assert not any("/issue/20001/" in url for url in transport.urls_asked())
