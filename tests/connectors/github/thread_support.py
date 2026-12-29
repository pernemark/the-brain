"""Helpers of the M05-8 tests: synthetic issues, pull requests, comments and their exchanges.

Synthetic data only: the organisations ``synthetic-org`` (500) and ``synthetic-org-2`` (600), the
repositories ``alpha`` (101) and ``beta`` (205), the users ``synthetic-user-N``; the hosts
``api.github.com`` (replayed, never reached) and ``ghes.example.test``. Nothing is recorded from
GitHub or any other server.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from brain.connectors.github import GitHubConnector, thread_policy
from brain.connectors.github.thread_policy import Kind, ThreadId
from brain.connectors.github.thread_view_policy import text_digest
from brain.core.connector_api import ItemRef, Source
from brain.testing.fake_fetch import Exchange, load_exchanges
from tests.connectors.github.rest_support import ok
from tests.connectors.github.sync_support import (
    API,
    LISTED,
    ORG,
    ORG_ID,
    StubClient,
    issues_url,
    org_exchanges,
    pulls_url,
    record,
    repo_url,
)

FIXTURES = Path(__file__).parent / "fixtures" / "threads"
ALPHA = 101
BETA = 205
WEB = "https://github.com"
GHES_WEB = "https://ghes.example.test"
UPDATED = "2026-05-02T10:00:00Z"
BODY_CANARY = "LEAK-CANARY-GH-ISSUE-BODY"
PR_CANARY = "LEAK-CANARY-GH-PR-BODY"
COMMENT_CANARY = "LEAK-CANARY-GH-COMMENT"
TITLE_CANARY = "LEAK-CANARY-GH-TITLE"
MOVED_CANARY = "LEAK-CANARY-GH-MOVED"
NAMES = {ALPHA: "alpha", BETA: "beta"}


def fixture(name: str) -> list[Exchange]:
    return load_exchanges(FIXTURES / name)


def repo(
    repository_id: int = ALPHA,
    *,
    owner: str = ORG,
    owner_id: int = ORG_ID,
    name: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """A repository record named ``alpha``, ``beta`` or ``synthetic-repo-<id>``."""
    chosen = NAMES.get(repository_id) if name is None else name
    return record(repository_id, chosen, owner=owner, owner_id=owner_id, **extra)


def api_repo(owner: str = ORG, name: str = "alpha", api: str = API) -> str:
    return f"{api}/repos/{owner}/{name}"


def issue(
    number: int, *, owner: str = ORG, name: str = "alpha", api: str = API, **extra: Any
) -> dict[str, Any]:
    """An issue record (listing entry or ``GET .../issues/{number}`` body)."""
    base = api_repo(owner, name, api)
    value: dict[str, Any] = {
        "id": 900_000 + number,
        "number": number,
        "title": f"Synthetic issue {number}",
        "state": "open",
        "locked": False,
        "updated_at": UPDATED,
        "closed_at": None,
        "body": f"Synthetic issue body {number}",
        "user": {"login": "synthetic-user-1", "id": 1},
        "labels": [{"name": "synthetic-label"}],
        "comments": 0,
        "repository_url": base,
        "url": f"{base}/issues/{number}",
        "html_url": f"https://example.test/{owner}/{name}/issues/{number}",
    }
    value.update(extra)
    return value


def pull(
    number: int,
    repository_id: int = ALPHA,
    *,
    owner: str = ORG,
    name: str = "alpha",
    api: str = API,
    **extra: Any,
) -> dict[str, Any]:
    """A pull request record (listing entry or ``GET .../pulls/{number}`` body)."""
    base = api_repo(owner, name, api)
    value: dict[str, Any] = {
        "id": 800_000 + number,
        "number": number,
        "title": f"Synthetic pull request {number}",
        "state": "open",
        "locked": False,
        "updated_at": UPDATED,
        "closed_at": None,
        "draft": False,
        "merged_at": None,
        "body": f"Synthetic pull request body {number}",
        "user": {"login": "synthetic-user-2", "id": 2},
        "labels": [],
        "base": {
            "ref": "main",
            "repo": {
                "id": repository_id,
                "full_name": f"{owner}/{name}",
                "owner": {"login": owner, "id": ORG_ID},
                "disabled": False,
            },
        },
        "issue_url": f"{base}/issues/{number}",
        "url": f"{base}/pulls/{number}",
        "html_url": f"https://example.test/{owner}/{name}/pull/{number}",
    }
    value.update(extra)
    return value


def pull_in_issues(number: int, **extra: Any) -> dict[str, Any]:
    """A pull request as the issues listing gives it (an issue with a ``pull_request`` key)."""
    value = issue(number, **extra)
    value["pull_request"] = {"url": f"{API}/repos/{ORG}/alpha/pulls/{number}"}
    return value


def comment(
    issue_url: str, comment_id: int, body: str, login: str | None = "synthetic-user-3"
) -> dict[str, Any]:
    return {
        "id": comment_id,
        "issue_url": issue_url,
        "body": body,
        "user": None if login is None else {"login": login, "id": 3},
        "created_at": f"2026-05-0{comment_id % 9 + 1}T08:00:00Z",
    }


def thread_url(kind: str, repository_id: int, number: int, api: str = API) -> str:
    resource = "issues" if kind == "issue" else "pulls"
    return f"{api}/repositories/{repository_id}/{resource}/{number}"


def comments_url(repository_id: int, number: int, api: str = API, page: int = 1) -> str:
    url = f"{api}/repositories/{repository_id}/issues/{number}/comments?per_page=100"
    return url if page == 1 else f"{url}&page={page}"


def threads(
    repository_id: int,
    issues: Sequence[dict[str, Any]] = (),
    pulls: Sequence[dict[str, Any]] = (),
    *,
    api: str = API,
    times: int = 1,
    with_issues: bool = True,
) -> list[Exchange]:
    """The one-page issues (unless ``with_issues`` is False) and pulls listings."""
    found = [ok(pulls_url(repository_id, api), list(pulls), times=times)]
    if with_issues:
        found.insert(0, ok(issues_url(repository_id, api), list(issues), times=times))
    return found


def revision(kind: Kind, value: dict[str, Any], full: str = f"{ORG}/alpha") -> str:
    """The revision of the thread ``value`` in the repository ``full``."""
    digest = text_digest(ThreadId(kind, ALPHA, value["number"]), value, full)
    return thread_policy.revision(kind, value, digest)


def fetch_exchanges(
    kind: str,
    number: int,
    thread: dict[str, Any],
    comments: Sequence[dict[str, Any]] = (),
    *,
    repository: dict[str, Any] | None = None,
    api: str = API,
) -> list[Exchange]:
    """The repository record, the thread record and a one-page comments listing."""
    value = repo(ALPHA) if repository is None else repository
    return [
        ok(repo_url(value["id"], api), value),
        ok(thread_url(kind, value["id"], number, api), thread),
        ok(comments_url(value["id"], number, api), list(comments)),
    ]


def discover_exchanges(
    repositories: Sequence[dict[str, Any]],
    listings: dict[int, tuple[list[dict[str, Any]], list[dict[str, Any]]]],
) -> list[Exchange]:
    """Organisation ``synthetic-org`` listing ``repositories`` (each without a Git part,
    :func:`no_git`), and the thread listings of each id in ``listings``."""
    found = org_exchanges([no_git(value) for value in repositories])
    for repository_id, (issues, pulls) in listings.items():
        found += threads(repository_id, issues, pulls)
    return found


def no_git(value: dict[str, Any]) -> dict[str, Any]:
    """A listing entry whose Git part is the marker ``branch_unusable`` without a sync (no
    default branch), while it still lists threads (not ``disabled``)."""
    return value | {"default_branch": None}


def thread_stub(
    repositories: Sequence[dict[str, Any]],
    listings: dict[int, tuple[Sequence[dict[str, Any]], Sequence[dict[str, Any]]]],
    *,
    complete: bool = True,
) -> StubClient:
    """A stub client over ``repositories`` of ``synthetic-org`` and their thread listings."""
    from brain.connectors.github import Listing
    from tests.connectors.github.sync_support import org_object

    stub = StubClient(
        {("orgs", ORG): org_object()},
        {("orgs", ORG, "repos"): Listing(tuple(repositories), True)},
    )
    for repository_id, (issues, pulls) in listings.items():
        stub.listings[("repositories", repository_id, "issues")] = Listing(tuple(issues), complete)
        stub.listings[("repositories", repository_id, "pulls")] = Listing(tuple(pulls), complete)
    return stub


def ref(kind: str, number: int, repository_id: int = ALPHA) -> ItemRef:
    return ItemRef(f"repo/{repository_id}/{kind}/{number}", source_revision=LISTED)


async def fetch(connector: GitHubConnector, source: Source, kind: str, number: int) -> Any:
    return await connector.fetch(source, ref(kind, number))
