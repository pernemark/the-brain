"""M05-8 criterion 5: ``fetch`` of issues and pull requests (decisions 4 and 5).

Fixtures: ``fixtures/threads/private_issue.json``, ``private_pull.json`` and
``transferred_issue.json`` (synthetic); other exchanges are built here from made-up values. The
fetch layer runs for real over the replay transport.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import ListingIncomplete, ListingInvalid, ScopeMismatch
from brain.connectors.github import thread_policy as threads
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_reads import THREAD_GONE
from brain.core.connector_api import ItemDenied, ItemGone, ItemTooLarge
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import GHES
from tests.connectors.github.sync_support import (
    API,
    BAD,
    ORG,
    answer,
    config,
    link,
    ok,
    repo_url,
    run,
)
from tests.connectors.github.thread_support import (
    ALPHA,
    BETA,
    BODY_CANARY,
    COMMENT_CANARY,
    MOVED_CANARY,
    PR_CANARY,
    api_repo,
    comment,
    comments_url,
    fetch,
    fetch_exchanges,
    fixture,
    issue,
    pull,
    repo,
    revision,
    thread_url,
)

pytestmark = pytest.mark.anyio
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))
ISSUE_URL = f"{api_repo()}/issues/5"
ISSUE_VIEW = """Issue #5: Synthetic issue LEAK-CANARY-GH-TITLE
Repository: synthetic-org/alpha
State: open
Author: synthetic-user-1
Labels: synthetic-bug, synthetic-docs

Issue body LEAK-CANARY-GH-ISSUE-BODY
second line

Comment by synthetic-user-3 at 2026-05-03T08:00:00Z:
First comment

Comment by synthetic-user-4 at 2026-05-03T09:00:00Z:
Second comment

Comment by synthetic-user-5 at 2026-05-03T10:00:00Z:
Third LEAK-CANARY-GH-COMMENT"""
PULL_VIEW = """Pull request #6: Synthetic pull request
Repository: synthetic-org/alpha
State: closed
Merged: yes
Draft: no
Author: synthetic-user-2

Pull request body LEAK-CANARY-GH-PR-BODY

Comment by synthetic-user-3 at 2026-05-03T08:00:00Z:
Looks fine

Comment by synthetic-user-4 at 2026-05-03T08:00:00Z:
Merged

Comment by synthetic-user-5 at 2026-05-03T08:00:00Z:
Thanks LEAK-CANARY-GH-COMMENT"""


def _metadata(item: Any) -> list[str]:
    return [
        item.title,
        item.path,
        item.canonical_url,
        item.source_revision,
        item.ref.external_id,
        item.ref.path or "",
        item.ref.source_revision or "",
        repr(item),
    ]


async def test_issue_view() -> None:
    built = run(fixture("private_issue.json"))
    item = await fetch(built.connector, built.source, "issue", 5)
    assert item.content == ISSUE_VIEW.encode("utf-8")
    assert item.media_type == "text/plain; charset=utf-8"
    assert item.title == "synthetic-org/alpha#5: Synthetic issue LEAK-CANARY-GH-TITLE"
    assert item.path == item.ref.path == "synthetic-org/alpha/issues/5"
    assert item.canonical_url == "https://github.com/synthetic-org/alpha/issues/5"
    assert item.ref.external_id == "repo/101/issue/5"
    assert item.source_revision.startswith("state:")
    assert item.source_revision == item.ref.source_revision
    assert item.owner is None
    for canary in (BODY_CANARY, COMMENT_CANARY):
        assert canary.encode() in item.content
        assert all(canary not in text for text in _metadata(item))
    assert built.urls() == [
        repo_url(ALPHA),
        thread_url("issue", ALPHA, 5),
        comments_url(ALPHA, 5),
        comments_url(ALPHA, 5, page=2),
    ]
    built.transport.assert_all_used()


async def test_pull_view() -> None:
    built = run(fixture("private_pull.json"))
    item = await fetch(built.connector, built.source, "pull", 6)
    assert item.content == PULL_VIEW.encode("utf-8")
    assert item.media_type == "text/plain; charset=utf-8"
    assert item.title == "synthetic-org/alpha#6: Synthetic pull request"
    assert item.path == "synthetic-org/alpha/pull/6"
    assert item.canonical_url == "https://github.com/synthetic-org/alpha/pull/6"
    assert item.ref.external_id == "repo/101/pull/6"
    for canary in (PR_CANARY, COMMENT_CANARY):
        assert canary.encode() in item.content
        assert all(canary not in text for text in _metadata(item))
    assert built.urls()[1] == thread_url("pull", ALPHA, 6)
    built.transport.assert_all_used()


async def test_revision_equals_listing() -> None:
    record = issue(5, title="Same")
    built = run(fetch_exchanges("issue", 5, record))
    item = await fetch(built.connector, built.source, "issue", 5)
    assert item.source_revision == revision("issue", record)


async def test_value_types_left_out() -> None:
    record = pull(6, labels=[{"name": 7}, "plain", {"name": "kept"}], draft="true")
    del record["user"]
    comments = [comment(f"{api_repo()}/issues/6", 1, "anonymous", login=None)]
    built = run(fetch_exchanges("pull", 6, record, comments))
    item = await fetch(built.connector, built.source, "pull", 6)
    text = item.content.decode()
    assert "Author:" not in text
    assert "Draft:" not in text
    assert "Labels: kept\n" in text
    assert "Merged: no" in text
    assert "\nComment at 2026-05-02T08:00:00Z:\nanonymous" in text
    bare = issue(5, title=None, state=7, body=None, labels="x")
    built = run(fetch_exchanges("issue", 5, bare))
    text = (await fetch(built.connector, built.source, "issue", 5)).content.decode()
    assert text == "Issue #5\nRepository: synthetic-org/alpha\nAuthor: synthetic-user-1\n"


async def test_text_cleaned() -> None:
    record = issue(5, body="nul\x00here lone \ud800 end", title="one\nline\u2028title")
    comments = [comment(ISSUE_URL, 1, "c\x00omment \udfff", login="synthetic-user-3\r\nX: y")]
    built = run(fetch_exchanges("issue", 5, record, comments))
    item = await fetch(built.connector, built.source, "issue", 5)
    text = item.content.decode("utf-8")
    assert "\x00" not in text
    assert "nulhere lone \ufffd end" in text
    assert "comment \ufffd" in text
    assert "Issue #5: one line title\n" in text
    assert "Comment by synthetic-user-3  X: y at " in text
    assert item.title == "synthetic-org/alpha#5: one line title"
    part = "x" * 1000 + "\u00e9" * 100  # 1200 bytes; the cut lands in a run of 2-byte characters
    exchanges = fetch_exchanges("issue", 5, issue(5, body=part))[:2]
    page2 = comments_url(ALPHA, 5, page=2)
    exchanges += [
        ok(comments_url(ALPHA, 5), [comment(ISSUE_URL, 1, part)], (link(page2),)),
        ok(page2, [comment(ISSUE_URL, 2, part)]),
    ]
    built = run(exchanges, max_item_bytes=2500)
    cut = await fetch(built.connector, built.source, "issue", 5)
    assert 2497 <= len(cut.content) <= 2500
    cut.content.decode("utf-8")  # a character boundary: strict decoding succeeds


async def test_number_mismatch_is_gone() -> None:
    built = run(fetch_exchanges("issue", 5, issue(6))[:2])
    with pytest.raises(ItemGone) as raised:
        await fetch(built.connector, built.source, "issue", 5)
    assert str(raised.value) == THREAD_GONE
    built = run(fetch_exchanges("pull", 5, pull(5) | {"number": "5"})[:2])
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "pull", 5)


async def test_issue_record_with_pull_request_is_gone() -> None:
    record = issue(5, pull_request={"url": f"{api_repo()}/pulls/5"})
    built = run(fetch_exchanges("issue", 5, record)[:2])
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "issue", 5)


async def test_pull_of_other_repository_is_gone() -> None:
    for record in (pull(5, BETA), pull(5, base={"repo": None}), pull(5, base=None)):
        built = run(fetch_exchanges("pull", 5, record)[:2])
        with pytest.raises(ItemGone):
            await fetch(built.connector, built.source, "pull", 5)
    built = run(fetch_exchanges("pull", 5, pull(5, issue_url=None))[:2])
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "pull", 5)


def _redirected() -> list[Exchange]:
    """``GET /repositories/101/issues/5`` answers a 301 to issue 5 of repository 205 (inside the
    API base, so the fetch layer follows it), which answers the moved issue's record."""
    moved = fixture("transferred_issue.json")
    target = thread_url("issue", BETA, 5)
    return [
        moved[0],
        answer(thread_url("issue", ALPHA, 5), 301, (("Location", target),)),
        Exchange("GET", target, 200, moved[1].headers, moved[1].body),
    ]


@pytest.mark.parametrize("how", ["direct", "redirect"])
async def test_transferred_issue_same_number_is_gone(how: str) -> None:
    exchanges = fixture("transferred_issue.json") if how == "direct" else _redirected()
    built = run(exchanges)
    with pytest.raises(ItemGone) as raised:
        await fetch(built.connector, built.source, "issue", 5)
    for text in (str(raised.value), repr(raised.value), repr(raised.value.args)):
        assert MOVED_CANARY not in text
    assert raised.value.__context__ is None
    assert comments_url(ALPHA, 5) not in built.urls()
    if how == "redirect":
        assert built.urls()[-1] == thread_url("issue", BETA, 5)


REPOSITORY_URLS = {
    "login-case": "https://api.github.com/repos/Synthetic-org/alpha",
    "trailing-slash": "https://api.github.com/repos/synthetic-org/alpha/",
    "http": "http://api.github.com/repos/synthetic-org/alpha",
    "other-host": "https://ghes.example.test/api/v3/repos/synthetic-org/alpha",
    "ghes-no-api-path": "https://ghes.example.test/repos/synthetic-org/alpha",
    "other-name": "https://api.github.com/repos/synthetic-org/beta",
    "not-str": None,
}


@pytest.mark.parametrize("value", REPOSITORY_URLS.values(), ids=REPOSITORY_URLS.keys())
async def test_repository_url_compared_exactly(value: Any) -> None:
    ghes = value is not None and value.endswith("/repos/synthetic-org/alpha") and "ghes" in value
    api = GHES if ghes and "api/v3" not in value else API
    settings = config(api_url=api)
    record = issue(5, repository_url=value)
    built = run(fetch_exchanges("issue", 5, record, api=api)[:2], settings=settings)
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "issue", 5)


async def test_repository_url_ghes_bound() -> None:
    """The positive GHES case: ``repository_url`` under ``/api/v3`` binds."""
    record = issue(5, api=GHES)
    assert record["repository_url"] == "https://ghes.example.test/api/v3/repos/synthetic-org/alpha"
    built = run(fetch_exchanges("issue", 5, record, api=GHES), settings=config(api_url=GHES))
    item = await fetch(built.connector, built.source, "issue", 5)
    assert item.canonical_url == "https://ghes.example.test/synthetic-org/alpha/issues/5"


OUT_OF_SCOPE = {
    "owner-not-configured": repo(ALPHA, owner_id=999),
    "other-id": repo(BETA) | {"id": BETA},
    "unusable-name": repo(ALPHA, name="bad name!"),
    "not-an-object": ["x"],
}


@pytest.mark.parametrize("value", OUT_OF_SCOPE.values(), ids=OUT_OF_SCOPE.keys())
async def test_repository_out_of_scope_is_gone(value: Any) -> None:
    built = run([ok(repo_url(ALPHA), value)])
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "issue", 5)
    assert built.urls() == [repo_url(ALPHA)]


async def test_comment_of_other_thread() -> None:
    comments = [
        comment(ISSUE_URL, 1, "own"),
        comment(f"{api_repo()}/issues/6", 2, "another thread's comment"),
    ]
    built = run(fetch_exchanges("issue", 5, issue(5), comments))
    with pytest.raises(ScopeMismatch) as raised:
        await fetch(built.connector, built.source, "issue", 5)
    assert not isinstance(raised.value, ItemGone)
    assert raised.value.__context__ is None
    for wrong in (f"{ISSUE_URL}/", ISSUE_URL.replace("synthetic-org", "Synthetic-org"), None, 5):
        built = run(
            fetch_exchanges(
                "issue", 5, issue(5), [comment(ISSUE_URL, 1, "x") | {"issue_url": wrong}]
            )
        )
        with pytest.raises(ScopeMismatch):
            await fetch(built.connector, built.source, "issue", 5)


async def test_comment_entry_not_object() -> None:
    """A stub-free check through the client: a list entry is refused by the client itself."""
    from brain.connectors.github import ApiError

    built = run(fetch_exchanges("issue", 5, issue(5), [["not", "an", "object"]]))  # type: ignore[list-item]
    with pytest.raises((ApiError, ListingInvalid)):
        await fetch(built.connector, built.source, "issue", 5)


COMMENT_PAGE2 = comments_url(ALPHA, 5, page=2)
INCOMPLETE: dict[str, tuple[tuple[str, str], ...]] = {
    "dropped-no-link": (BAD,),
    "other-origin": (link(COMMENT_PAGE2.replace("https://api.github.com", "https://other.test")),),
}


@pytest.mark.parametrize("headers", INCOMPLETE.values(), ids=INCOMPLETE.keys())
async def test_comments_incomplete(headers: tuple[tuple[str, str], ...]) -> None:
    exchanges = fetch_exchanges("issue", 5, issue(5))[:2]
    first = [comment(ISSUE_URL, 1, "one")]
    exchanges += [
        ok(comments_url(ALPHA, 5), first, (link(COMMENT_PAGE2),)),
        ok(COMMENT_PAGE2, [comment(ISSUE_URL, 2, "two")], headers),
    ]
    built = run(exchanges)
    with pytest.raises(ListingIncomplete):
        await fetch(built.connector, built.source, "issue", 5)


def _failing(where: str, status: int, headers: tuple[tuple[str, str], ...] = ()) -> Any:
    exchanges = fetch_exchanges("issue", 5, issue(5))
    index = {"repository": 0, "thread": 1, "comments": 2}[where]
    exchanges[index] = answer(exchanges[index].url, status, headers)
    return exchanges[: index + 1]


@pytest.mark.parametrize("where", ["repository", "thread", "comments"])
@pytest.mark.parametrize("status", [404, 410])
async def test_gone(where: str, status: int) -> None:
    built = run(_failing(where, status))
    with pytest.raises(ItemGone):
        await fetch(built.connector, built.source, "issue", 5)


@pytest.mark.parametrize("where", ["repository", "thread", "comments"])
@pytest.mark.parametrize("headers", [(), DROPPED_LIMIT], ids=["plain", "limit-dropped"])
async def test_403_is_denied_never_gone(where: str, headers: tuple[tuple[str, str], ...]) -> None:
    built = run(_failing(where, 403, headers))
    with pytest.raises(ItemDenied) as raised:
        await fetch(built.connector, built.source, "issue", 5)
    assert not isinstance(raised.value, ItemGone)


@pytest.mark.parametrize("where", ["thread", "comments"])
async def test_too_large(where: str) -> None:
    big = "x" * 6000
    record = issue(5, body=big) if where == "thread" else issue(5)
    comments = [comment(ISSUE_URL, 1, big)] if where == "comments" else []
    built = run(fetch_exchanges("issue", 5, record, comments), max_item_bytes=4000)
    with pytest.raises(ItemTooLarge) as raised:
        await fetch(built.connector, built.source, "issue", 5)
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None


async def test_no_etag_sent() -> None:
    exchanges = [
        Exchange(e.method, e.url, e.status, (*e.headers, ("ETag", '"synthetic-etag"')), e.body)
        for e in fixture("private_issue.json")
    ]
    built = run(exchanges)
    await fetch(built.connector, built.source, "issue", 5)
    assert built.transport.sent
    for hop in built.transport.sent:
        assert hop.header("If-None-Match") is None


async def test_no_url_in_text_followed() -> None:
    body = (
        f"See {API}/repositories/205/issues/1 and https://github.com/{ORG}/beta/issues/2 "
        f"and @synthetic-user-9 and {API}/orgs/{ORG}"
    )
    record = issue(5, body=body)
    comments = [comment(ISSUE_URL, 1, f"{API}/repositories/101/collaborators")]
    exchanges = fetch_exchanges("issue", 5, record, comments)
    exchanges[2] = ok(comments_url(ALPHA, 5), comments, (link(comments_url(ALPHA, 5, page=2)),))
    exchanges.append(ok(comments_url(ALPHA, 5, page=2), []))
    built = run(exchanges)
    await fetch(built.connector, built.source, "issue", 5)
    assert len(built.urls()) == 4
    built.transport.assert_all_used()


def test_thread_id_of_fixture() -> None:
    assert threads.parse_external_id("repo/101/issue/5") == ThreadId("issue", ALPHA, 5)
