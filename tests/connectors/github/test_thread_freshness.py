"""M05-8 criterion 7: freshness, transfers and revocation of thread evidence (decision 7; D5,
D13). No conditional request, and nothing kept for longer than the minute of M05-22 (that minute
is ``test_kept_evidence.py``). Synthetic values only.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import PUBLIC, ItemGone, PermissionUnknown
from brain.testing.fake_fetch import Exchange, ReplayTransport
from tests.connectors.github.sync_support import (
    BAD,
    START,
    collaborator,
    collaborators_url,
    link,
    ok,
    org_exchanges,
    permission_exchanges,
    repo_team,
    repo_url,
    run,
    teams_url,
    tree_team,
)
from tests.connectors.github.thread_support import (
    ALPHA,
    BETA,
    MOVED_CANARY,
    api_repo,
    comments_url,
    fetch,
    issue,
    no_git,
    pull,
    ref,
    repo,
    thread_url,
    threads,
)

pytestmark = pytest.mark.anyio
KINDS = ["issue", "pull"]
ETAG = (("ETag", '"synthetic-etag"'),)
TREE = [tree_team(1), tree_team(10, 1)]


def record_of(kind: str, number: int = 5, **extra: Any) -> dict[str, Any]:
    return issue(number, **extra) if kind == "issue" else pull(number, **extra)


def tagged(exchanges: list[Exchange]) -> list[Exchange]:
    return [replace(e, headers=(*e.headers, *ETAG)) for e in exchanges]


def bound(kind: str, evidence: list[Exchange], thread: Any = None) -> list[Exchange]:
    """``evidence``, the reads of repository 101, then the record of its thread 5 (M05-22: both
    are bound with the record that the evidence is made from)."""
    value = record_of(kind) if thread is None else thread
    return [*evidence, ok(thread_url(kind, ALPHA, 5), value)]


def private(collaborators: list[int], teams: tuple[int, ...] = ()) -> list[Exchange]:
    value = repo(ALPHA)
    tree = TREE if teams else None
    listed = [repo_team(team) for team in teams]
    return permission_exchanges(
        ALPHA, value, [collaborator(n) for n in collaborators], listed, tree
    )


def _no_etag_sent(built: Any) -> None:
    assert built.transport.sent
    for hop in built.transport.sent:
        assert hop.header("If-None-Match") is None, hop.url


@pytest.mark.parametrize("kind", KINDS)
async def test_no_conditional_requests(kind: str) -> None:
    rounds = []
    for _ in range(2):
        rounds += tagged(bound(kind, private([7])))
        rounds += tagged(
            [
                ok(repo_url(ALPHA), repo(ALPHA)),
                ok(thread_url(kind, ALPHA, 5), record_of(kind)),
                ok(comments_url(ALPHA, 5), []),
            ]
        )
        rounds += tagged(org_exchanges([no_git(repo(ALPHA))]))
        rounds += tagged(threads(ALPHA, [issue(1)], [pull(2)]))
        rounds += tagged(org_exchanges([no_git(repo(ALPHA))]))
        rounds += tagged(threads(ALPHA, [issue(1)], [pull(2)]))
    built = run(ReplayTransport(rounds))
    for _ in range(2):
        await built.connector.permissions(built.source, ref(kind, 5))
        await fetch(built.connector, built.source, kind, 5)
        await built.connector.discover(built.source)
        await built.connector.changes(built.source, None)
    _no_etag_sent(built)
    built.transport.assert_all_used()


@pytest.mark.parametrize("kind", KINDS)
async def test_no_cache_after_the_minute(kind: str) -> None:
    first = bound(kind, private([7, 8]))
    second = bound(kind, private([7]))
    built = run(ReplayTransport([*first, *second]))
    before = await built.connector.permissions(built.source, ref(kind, 5))
    built.later()
    after = await built.connector.permissions(built.source, ref(kind, 5))
    assert before.principal_strings() == ["github:user/github.com/7", "github:user/github.com/8"]
    assert after.principal_strings() == ["github:user/github.com/7"]
    assert before.read_at == START
    assert after.read_at > before.read_at
    assert built.ticks.log == [0, len(first)]  # the second clock read is before its requests
    assert built.urls() == [e.url for e in first] * 2
    built.transport.assert_all_used()


def _page2(collaborators: list[list[int]]) -> list[Exchange]:
    """A private repository whose collaborators come in pages."""
    pages = [[collaborator(n) for n in page] for page in collaborators]
    found = [ok(repo_url(ALPHA), repo(ALPHA))]
    for number, page in enumerate(pages, start=1):
        url = collaborators_url(ALPHA, page=number)
        more = (link(collaborators_url(ALPHA, page=number + 1)),) if number < len(pages) else ()
        found.append(ok(url, page, more))
    found.append(ok(teams_url(ALPHA), []))
    return found


REVOCATIONS: dict[str, tuple[Any, Any, str]] = {
    "page-2-collaborator": (
        lambda: _page2([[7], [8]]),
        lambda: _page2([[7], []]),
        "github:user/github.com/8",
    ),
    "team": (lambda: private([7], (10,)), lambda: private([7]), "github:team/github.com/10"),
    "public-to-private": (
        lambda: [ok(repo_url(ALPHA), repo(ALPHA, visibility="public"))],
        lambda: private([7]),
        PUBLIC,
    ),
    "internal-to-private": (
        lambda: permission_exchanges(
            ALPHA, repo(ALPHA, visibility="internal"), [collaborator(7)], []
        ),
        lambda: private([7]),
        "github:org-members/github.com/500",
    ),
    "disabled": (
        lambda: private([7]),
        lambda: [ok(repo_url(ALPHA), repo(ALPHA, disabled=True))],
        "github:user/github.com/7",
    ),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(("before", "after", "lost"), REVOCATIONS.values(), ids=REVOCATIONS.keys())
async def test_revoked_between_calls(kind: str, before: Any, after: Any, lost: str) -> None:
    first, second = before(), after()
    built = run(ReplayTransport([*bound(kind, first), *bound(kind, second)]))
    old = await built.connector.permissions(built.source, ref(kind, 5))
    built.later()
    new = await built.connector.permissions(built.source, ref(kind, 5))
    assert lost in old.principal_strings()
    assert lost not in new.principal_strings()
    built.transport.assert_all_used()


def _moved(number: int, repository: str, body: str) -> dict[str, Any]:
    return issue(number, name=repository, body=body)


async def test_transfer_private_to_public() -> None:
    """Issue 5 of private ``alpha`` (101) moved to public ``beta`` (205) as issue 9. GitHub
    redirects the old path; the record names the new repository."""
    moved = _moved(9, "beta", MOVED_CANARY)
    public = repo(BETA, visibility="public")
    exchanges = [
        ok(repo_url(ALPHA), repo(ALPHA)),
        ok(thread_url("issue", ALPHA, 5), moved),  # what the followed redirect answers
        *bound("issue", private([7]), moved),
        ok(repo_url(BETA), public),
        ok(thread_url("issue", BETA, 9), moved),
    ]
    built = run(exchanges)
    with pytest.raises(ItemGone) as gone:
        await fetch(built.connector, built.source, "issue", 5)
    assert MOVED_CANARY not in repr(gone.value)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref("issue", 5))
    assert str(raised.value) == fail.THREAD
    evidence = await built.connector.permissions(built.source, ref("issue", 9, BETA))
    assert evidence.principal_strings() == [PUBLIC]
    built.transport.assert_all_used()


async def test_transfer_public_to_private() -> None:
    """Issue 5 of public ``beta`` (205) moved to private ``alpha`` (101), keeping number 5."""
    moved = _moved(5, "alpha", MOVED_CANARY)
    public = repo(BETA, visibility="public")
    exchanges = [
        ok(repo_url(BETA), public),
        ok(thread_url("issue", BETA, 5), moved),
        ok(repo_url(BETA), public),
        ok(thread_url("issue", BETA, 5), moved),
        *bound("issue", private([7]), moved),
    ]
    built = run(exchanges)
    with pytest.raises(ItemGone) as gone:
        await built.connector.fetch(built.source, ref("issue", 5, BETA))
    assert MOVED_CANARY not in repr(gone.value)
    with pytest.raises(PermissionUnknown):
        await built.connector.permissions(built.source, ref("issue", 5, BETA))
    evidence = await built.connector.permissions(built.source, ref("issue", 5))
    assert evidence.principal_strings() == ["github:user/github.com/7"]
    assert PUBLIC not in evidence.principal_strings()
    assert moved["repository_url"] == api_repo()


@pytest.mark.parametrize("kind", KINDS)
async def test_incomplete_repository_listing_unknown(kind: str) -> None:
    found = [
        ok(repo_url(ALPHA), repo(ALPHA)),
        ok(collaborators_url(ALPHA), [collaborator(7)], (link(collaborators_url(ALPHA, page=2)),)),
        ok(collaborators_url(ALPHA, page=2), [collaborator(8)], (BAD,)),
        ok(teams_url(ALPHA), []),
    ]
    built = run(bound(kind, found))
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref(kind, 5))
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
