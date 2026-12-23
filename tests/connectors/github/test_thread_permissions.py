"""M05-8 criterion 6: ``permissions()`` of issues and pull requests (decision 7; D5).

A thread's evidence is its repository's, read with the record that the thread is then bound with
(``docs/work/M05-22.md`` decision 6). Synthetic values only.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain.connectors.github import ApiUnavailable, RateLimited
from brain.connectors.github import unknown_policy as fail
from brain.core.connector_api import ItemDenied, ItemGone, ItemRef, PermissionUnknown
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import NOW
from tests.connectors.github.sync_support import (
    START,
    answer,
    collaborator,
    config,
    ok,
    permission_exchanges,
    repo_team,
    repo_url,
    run,
    tree_team,
)
from tests.connectors.github.sync_support import ref as repo_ref
from tests.connectors.github.test_thread_policy import REFUSED
from tests.connectors.github.thread_support import (
    ALPHA,
    BETA,
    issue,
    pull,
    ref,
    repo,
    thread_url,
)

pytestmark = pytest.mark.anyio
KINDS = ["issue", "pull"]
TREE = [tree_team(1), tree_team(10, 1), tree_team(11, 10), tree_team(12, 11), tree_team(20)]
DROPPED_LIMIT = (("X-RateLimit-Remaining", "0\x01"), ("Retry-After", "5\x01"))


def record_of(kind: str, number: int = 5, **extra: Any) -> dict[str, Any]:
    return issue(number, **extra) if kind == "issue" else pull(number, **extra)


def evidence_exchanges(case: str) -> tuple[list[Exchange], dict[str, Any]]:
    """The requests of ``repository_permissions`` for repository 101 in ``case``, and the
    settings."""
    if case == "private":
        value = repo(ALPHA)
        found = permission_exchanges(
            ALPHA, value, [collaborator(7), collaborator(8)], [repo_team(10)], TREE
        )
        return found, config()
    if case == "internal":
        value = repo(ALPHA, visibility="internal")
        return permission_exchanges(ALPHA, value, [collaborator(7)], []), config()
    if case.startswith("public"):
        value = repo(ALPHA, visibility="public")
        return [ok(repo_url(ALPHA), value)], config(anonymous_public=case == "public-anonymous")
    value = repo(ALPHA, disabled=True)
    return [ok(repo_url(ALPHA), value)], config()


def bound_exchanges(kind: str, case: str = "private") -> tuple[list[Exchange], dict[str, Any]]:
    found, settings = evidence_exchanges(case)
    return [*found, ok(thread_url(kind, ALPHA, 5), record_of(kind))], settings


CASES = ["private", "internal", "public-anonymous", "public-signed-in", "disabled"]


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("case", CASES)
async def test_equals_repository_evidence(kind: str, case: str) -> None:
    exchanges, settings = bound_exchanges(kind, case)
    built = run(exchanges, settings=settings)
    thread = await built.connector.permissions(built.source, ref(kind, 5))
    alone, settings = evidence_exchanges(case)
    plain = run(alone, settings=settings)
    expected = await plain.connector.permissions(plain.source, repo_ref(ALPHA, plain))
    assert thread.principals == expected.principals
    assert thread.principal_strings() == expected.principal_strings()
    assert thread.read_at == expected.read_at == START
    if case == "private":
        assert thread.principal_strings() == sorted(
            [
                "github:team/github.com/10",
                "github:team/github.com/11",
                "github:team/github.com/12",
                "github:user/github.com/7",
                "github:user/github.com/8",
            ]
        )
    built.transport.assert_all_used()


@pytest.mark.parametrize("kind", KINDS)
async def test_request_order(kind: str) -> None:
    exchanges, _ = bound_exchanges(kind)
    built = run(exchanges)
    await built.connector.permissions(built.source, ref(kind, 5))
    assert built.urls() == [exchange.url for exchange in exchanges]
    assert built.urls()[0] == repo_url(ALPHA)
    assert built.urls()[-1] == thread_url(kind, ALPHA, 5)
    assert built.urls().count(repo_url(ALPHA)) == 1
    assert not any("/comments" in url for url in built.urls())


@pytest.mark.parametrize("kind", KINDS)
async def test_read_at_before_first_request(kind: str) -> None:
    exchanges, _ = bound_exchanges(kind)
    built = run(exchanges)
    evidence = await built.connector.permissions(built.source, ref(kind, 5))
    assert built.ticks.calls == 1
    assert built.ticks.log == [0]  # no request was asked before the clock was read
    assert evidence.read_at == START


UNBOUND: dict[str, tuple[str, Any, dict[str, Any] | None]] = {
    "number-mismatch": ("issue", issue(6), None),
    "issue-with-pull-request": ("issue", issue(5, pull_request={"url": "x"}), None),
    "transferred-same-number": ("issue", issue(5, name="beta"), None),
    "base-of-other-repository": ("pull", pull(5, BETA), None),
    "issue-url-not-str": ("pull", pull(5, issue_url=None), None),
    "repository-out-of-scope": ("issue", issue(5), repo(ALPHA, owner_id=999)),
    "unusable-name": ("issue", issue(5, name="bad name!"), repo(ALPHA, name="bad name!")),
}


@pytest.mark.parametrize(("kind", "value", "repository"), UNBOUND.values(), ids=UNBOUND.keys())
async def test_unbound_is_unknown(kind: str, value: Any, repository: Any) -> None:
    exchanges, _ = evidence_exchanges("private")
    if repository is not None:
        exchanges[0] = ok(repo_url(ALPHA), repository)
    built = run([*exchanges, ok(thread_url(kind, ALPHA, 5), value)])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref(kind, 5))
    outside = repository is not None and repository["owner"]["id"] == 999
    assert str(raised.value) == (fail.OUT_OF_SCOPE if outside else fail.THREAD)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    asked = [exchange.url for exchange in exchanges]
    if outside:
        assert built.urls() == asked[:1]
    else:  # an unusable name binds nothing, whatever the thread's record says
        assert built.urls() in (asked, [*asked, thread_url(kind, ALPHA, 5)])


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("status", [404, 410, 403])
async def test_thread_gone_and_denied(kind: str, status: int) -> None:
    for headers in ((), DROPPED_LIMIT):
        failure = answer(thread_url(kind, ALPHA, 5), status, headers)
        built = run([*evidence_exchanges("private")[0], failure])
        expected = ItemDenied if status == 403 else ItemGone
        with pytest.raises(expected) as raised:
            await built.connector.permissions(built.source, ref(kind, 5))
        assert not isinstance(raised.value, PermissionUnknown)
        if status == 403:
            assert not isinstance(raised.value, ItemGone)


def _bad_json(url: str) -> Exchange:
    return Exchange("GET", url, 200, (("Content-Type", "application/json"),), b"[1,")


def _redirect(url: str) -> Exchange:
    return answer(url, 307, (("Location", "https://other.test/repositories/101/issues/5"),))


FAILURES = {"redirect": _redirect, "json": _bad_json}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("where", ["repository", "thread"])
@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES.keys())
async def test_api_error_unknown(kind: str, where: str, failure: Any) -> None:
    if where == "repository":
        exchanges = [failure(repo_url(ALPHA)), ok("https://other.test/repositories/101/issues/5")]
    else:
        exchanges = [*evidence_exchanges("private")[0], failure(thread_url(kind, ALPHA, 5))]
        exchanges.append(ok("https://other.test/repositories/101/issues/5", issue(5)))
    built = run(exchanges)
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ref(kind, 5))
    assert str(raised.value) == fail.UNREADABLE
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert any("collaborators" in url for url in built.urls()) is (where == "thread")


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("where", ["repository", "thread"])
async def test_operational_errors_propagate(kind: str, where: str) -> None:
    url = repo_url(ALPHA) if where == "repository" else thread_url(kind, ALPHA, 5)
    reset = (("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(NOW + 3600))))

    def failing(failure: Exchange) -> list[Exchange]:
        head = [] if where == "repository" else evidence_exchanges("private")[0]
        return [*head, failure]

    built = run(failing(answer(url, 403, reset)))
    with pytest.raises(RateLimited):
        await built.connector.permissions(built.source, ref(kind, 5))
    built = run(failing(answer(url, 503, times=3)))
    with pytest.raises(ApiUnavailable):
        await built.connector.permissions(built.source, ref(kind, 5))


UNKNOWN_IDS = [value for value in REFUSED if value not in ("repo/7", "repo/7/file/x")]


@pytest.mark.parametrize("value", UNKNOWN_IDS)
async def test_unknown_external_id(value: str) -> None:
    built = run([])
    with pytest.raises(PermissionUnknown) as raised:
        await built.connector.permissions(built.source, ItemRef(value))
    assert str(raised.value) == fail.ITEM_ID
    with pytest.raises(ItemGone):
        await built.connector.fetch(built.source, ItemRef(value))
    assert built.urls() == []


@pytest.mark.parametrize("kind", KINDS)
async def test_no_principal_from_thread(kind: str) -> None:
    people: dict[str, Any] = {
        "user": {"login": "synthetic-user-21", "id": 21},
        "assignees": [{"login": "synthetic-user-22", "id": 22}],
        "assignee": {"login": "synthetic-user-22", "id": 22},
        "requested_reviewers": [{"login": "synthetic-user-23", "id": 23}],
        "requested_teams": [{"id": 30, "slug": "synthetic-team-30"}],
    }
    value = record_of(kind, **people)
    found = permission_exchanges(ALPHA, repo(ALPHA), [collaborator(7)], [])
    built = run([*found, ok(thread_url(kind, ALPHA, 5), value)])
    evidence = await built.connector.permissions(built.source, ref(kind, 5))
    assert evidence.principal_strings() == ["github:user/github.com/7"]
