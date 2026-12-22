"""M05-8 criterion 9: no thread text or canary leaves through a log, an error, a ``repr``, a
checkpoint or evidence (decision 8).

Each place gets its own canary. A usable login and repository name are the thread's path, title
and link by design, and the thread title is its title, so those are checked everywhere but in the
``Discovery``, ``ChangeBatch`` and fetched item that carry them as data; every other canary is
checked there too. Synthetic values only.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest

from brain.connectors.github import (
    ApiUnavailable,
    GitHubClient,
    ListingIncomplete,
    ListingInvalid,
    ListingUnavailable,
    ScopeMismatch,
)
from brain.connectors.github.sync_config_policy import parse_settings
from brain.connectors.github.thread_policy import ThreadId
from brain.connectors.github.thread_reads import bound_thread
from brain.core.connector_api import (
    Checkpoint,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    PermissionUnknown,
)
from brain.core.log import JsonFormatter
from brain.testing.fake_fetch import Exchange
from tests.connectors.github.rest_support import Reads
from tests.connectors.github.sync_support import (
    API,
    BAD,
    Run,
    answer,
    collaborator,
    collaborators_url,
    config,
    issues_url,
    link,
    ok,
    org_url,
    pulls_url,
    record,
    repo_url,
    repos_url,
    run,
    teams_url,
)
from tests.connectors.github.thread_support import (
    comment,
    comments_url,
    issue,
    no_git,
    pull,
    ref,
    thread_url,
)

pytestmark = pytest.mark.anyio
RID = 1001
TOKEN = "LEAK-CANARY-GH-TOKEN-0008"
LOGIN = "LEAK-CANARY-GH-LOGIN"  # usable: part of the path, title and link by design
CONFIGURED = "leak-canary-gh-orglogin"
NAME = "LEAK-CANARY-GH-REPONAME"  # usable: part of the path, title and link by design
TITLE = "LEAK-CANARY-GH-TITLE"  # the thread's own title fields by design
BODY = "LEAK-CANARY-GH-ISSUE-BODY"
PR_BODY = "LEAK-CANARY-GH-PR-BODY"
COMMENT = "LEAK-CANARY-GH-COMMENT"
MOVED = "LEAK-CANARY-GH-MOVED"
MEMBER = "LEAK-CANARY-GH-MEMBER"  # a commenter's or author's login
LABEL = "LEAK-CANARY-GH-LABEL"
OTHER_URL = f"{API}/repos/LEAK-CANARY-GH-REPOURL/x"
OTHER_ISSUE = f"{API}/repos/{LOGIN}/{NAME}/issues/LEAK-CANARY-GH-ISSUEURL"
BODY_4XX = b'{"message":"LEAK-CANARY-GH-BODYFOURXX"}'
BODY_5XX = b"LEAK-CANARY-GH-BODYFIVEXX"
ETAG = '"LEAK-CANARY-GH-ETAGVALUE"'
CONTENT = (BODY, PR_BODY, COMMENT, MOVED, MEMBER, LABEL)
DATA = (
    TOKEN,
    *CONTENT,
    "REPOURL",
    "ISSUEURL",
    "BODYFOURXX",
    "BODYFIVEXX",
    "BADNUMBER",
    "ETAGVALUE",
    CONFIGURED,
)
EVERY = (*DATA, LOGIN, NAME, TITLE)
ERRORS = (ListingIncomplete, ListingInvalid, ListingUnavailable, ScopeMismatch)


@pytest.fixture
def captured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    level = root.level
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        root.removeHandler(handler)
        root.setLevel(level)


def _settings() -> dict[str, Any]:
    return config(orgs=((CONFIGURED, 500),))


def _repo(**extra: Any) -> dict[str, Any]:
    return record(RID, NAME, owner=LOGIN, **extra)


def _issue(number: int = 5, **extra: Any) -> dict[str, Any]:
    value = issue(number, owner=LOGIN, name=NAME, **({"title": TITLE, "body": BODY} | extra))
    value["user"] = {"login": MEMBER, "id": 21}
    value["labels"] = [{"name": LABEL}]
    return value


def _pull(number: int = 6, **extra: Any) -> dict[str, Any]:
    value = pull(number, RID, owner=LOGIN, name=NAME, **({"title": TITLE, "body": PR_BODY} | extra))
    value["user"] = {"login": MEMBER, "id": 21}
    return value


def _issue_url(number: int = 5) -> str:
    return f"{API}/repos/{LOGIN}/{NAME}/issues/{number}"


def _comments(number: int = 5) -> list[dict[str, Any]]:
    return [comment(_issue_url(number), 1, COMMENT, login=MEMBER)]


def _etag(exchanges: list[Exchange]) -> list[Exchange]:
    for exchange in exchanges:
        exchange.headers = (*exchange.headers, ("ETag", ETAG))
    return exchanges


def _listings(issues: list[Any], pulls: list[Any]) -> list[Exchange]:
    return [
        ok(org_url(CONFIGURED), {"login": CONFIGURED, "id": 500, "type": "Organization"}),
        ok(repos_url(CONFIGURED), [no_git(_repo())]),
        ok(issues_url(RID), issues),
        ok(pulls_url(RID), pulls),
    ]


def _fetching(kind: str, value: Any, comments: list[Any] | None = None) -> list[Exchange]:
    number = 5 if kind == "issue" else 6
    found = [ok(repo_url(RID), _repo()), ok(thread_url(kind, RID, number), value)]
    if comments is not None:
        found.append(ok(comments_url(RID, number), comments))
    return found


def _evidence() -> list[Exchange]:
    return [
        ok(repo_url(RID), _repo()),
        ok(collaborators_url(RID), [collaborator(7) | {"login": MEMBER}]),
        ok(teams_url(RID), []),
    ]


def _chain(error: BaseException | None) -> Iterator[BaseException]:
    seen = 0
    while error is not None and seen < 10:
        yield error
        error = error.__cause__ or error.__context__
        seen += 1


def _clean(text: str, canaries: tuple[str, ...]) -> None:
    for canary in canaries:
        assert canary not in text, canary


def _check_error(error: BaseException) -> None:
    for each in _chain(error):
        _clean(str(each), EVERY)
        _clean(repr(each), EVERY)
        _clean(repr(each.args), EVERY)
    assert error.__cause__ is None
    assert error.__context__ is None


async def test_success_leaks_nothing(captured: io.StringIO) -> None:
    exchanges = _etag(
        [
            *_listings([_issue()], [_pull()]),
            *_listings([_issue()], [_pull()]),
            *_fetching("issue", _issue(), _comments()),
            *_fetching("pull", _pull(), _comments(6)),
            *_fetching("issue", _issue()),
            *_evidence(),
        ]
    )
    built = run(exchanges, settings=_settings(), reads=Reads(token=TOKEN))
    found = await built.connector.discover(built.source)
    batch = await built.connector.changes(built.source, None)
    item = await built.connector.fetch(built.source, ref("issue", 5, RID))
    pulled = await built.connector.fetch(built.source, ref("pull", 6, RID))
    evidence = await built.connector.permissions(built.source, ref("issue", 5, RID))
    # The body, comment and author canaries are in their own item's content only.
    for canary in (BODY, COMMENT, MEMBER, LABEL):
        assert canary.encode() in item.content
    assert PR_BODY.encode() in pulled.content
    assert BODY.encode() not in pulled.content
    assert PR_BODY.encode() not in item.content
    # The title canary is in the title fields only.
    assert TITLE in item.title
    assert all(TITLE in (change.title or "") for change in batch.changes[1:])
    for each in (item, pulled):
        for text in (each.path, each.canonical_url, each.source_revision, str(each.ref)):
            _clean(text, (*DATA, TITLE))
        _clean(repr(each), DATA)  # its repr shows its own title field
    for change in batch.changes:
        for text in (change.external_id, change.change_key, change.path or ""):
            _clean(text, (*DATA, TITLE))
        _clean(change.title or "", DATA)
        _clean(repr(change), DATA)
        _clean(change.source_revision or "", EVERY)
    for text in (repr(found), repr(found.items)):
        _clean(text, (*DATA, TITLE))  # discovered items carry no title
    _clean(repr(batch), DATA)
    for text in (
        repr(built.connector),
        str(built.connector),
        repr(parse_settings(built.source.config)),
        repr(evidence),
        repr(evidence.principal_strings()),
        batch.next_checkpoint.value,
        repr(batch.next_checkpoint),
        captured.getvalue(),
    ):
        _clean(text, EVERY)
    built.transport.assert_all_used()


async def test_bound_thread_repr_leaks_nothing() -> None:
    built = run(_fetching("issue", _issue()), settings=_settings(), reads=Reads(token=TOKEN))
    client = GitHubClient(built.source, clock=built.clock, sleep=built.clock.sleep)
    settings = parse_settings(built.source.config)
    thread = await bound_thread(client, settings, ThreadId("issue", RID, 5))
    assert thread is not None
    for text in (repr(thread), str(thread), repr(ThreadId("issue", RID, 5)), repr(client)):
        _clean(text, (*EVERY, "1001", "/5"))


Call = Callable[[Run], Awaitable[object]]


def _discover(built: Run) -> Awaitable[object]:
    return built.connector.discover(built.source)


def _changes(built: Run) -> Awaitable[object]:
    return built.connector.changes(built.source, Checkpoint("v3:thread:1001:3"))


def _fetch_issue(built: Run) -> Awaitable[object]:
    return built.connector.fetch(built.source, ref("issue", 5, RID))


def _fetch_pull(built: Run) -> Awaitable[object]:
    return built.connector.fetch(built.source, ref("pull", 6, RID))


def _permissions(built: Run) -> Awaitable[object]:
    return built.connector.permissions(built.source, ref("issue", 5, RID))


def _issues_page2(headers: tuple[tuple[str, str], ...]) -> list[Exchange]:
    found = _listings([], [])[:2]
    second = issues_url(RID, page=2)
    found += [ok(issues_url(RID), [_issue(1)], (link(second),)), ok(second, [_issue(2)], headers)]
    return found


FAILURES: dict[str, tuple[list[Exchange], Call, type[Exception]]] = {
    "pull-other-repository": (
        _listings([], [_pull(base={"repo": {"id": 9}})]),
        _discover,
        ScopeMismatch,
    ),
    "entry-bad-number": (
        _listings([_issue() | {"number": "LEAK-CANARY-GH-BADNUMBER"}], []),
        _changes,
        ListingInvalid,
    ),
    "number-clash": (_listings([_issue(6)], [_pull(6)]), _discover, ListingInvalid),
    "issues-incomplete": (_issues_page2((BAD,)), _discover, ListingIncomplete),
    "issues-403": (
        [*_listings([], [])[:2], answer(issues_url(RID), 403, data=BODY_4XX)],
        _changes,
        ListingUnavailable,
    ),
    "pulls-503": (
        [*_listings([], [])[:3], answer(pulls_url(RID), 503, data=BODY_5XX, times=3)],
        _discover,
        ApiUnavailable,
    ),
    "fetch-404": (
        [ok(repo_url(RID), _repo()), answer(thread_url("issue", RID, 5), 404, data=BODY_4XX)],
        _fetch_issue,
        ItemGone,
    ),
    "fetch-403": (
        [ok(repo_url(RID), _repo()), answer(thread_url("pull", RID, 6), 403, data=BODY_4XX)],
        _fetch_pull,
        ItemDenied,
    ),
    "fetch-number-mismatch": (_fetching("issue", _issue(7)), _fetch_issue, ItemGone),
    "fetch-transferred": (
        _fetching("issue", _issue(body=MOVED, repository_url=OTHER_URL)),
        _fetch_issue,
        ItemGone,
    ),
    "fetch-pull-other-base": (
        _fetching("pull", _pull(base={"repo": {"id": 9}})),
        _fetch_pull,
        ItemGone,
    ),
    "fetch-comment-other-thread": (
        _fetching("issue", _issue(), [comment(OTHER_ISSUE, 2, COMMENT, login=MEMBER)]),
        _fetch_issue,
        ScopeMismatch,
    ),
    "fetch-comment-not-object": (
        _fetching("issue", _issue(), [{"id": 3}, 5]),
        _fetch_issue,
        Exception,
    ),
    "fetch-comments-incomplete": (
        [
            *_fetching("issue", _issue()),
            ok(comments_url(RID, 5), _comments(), (link(comments_url(RID, 5, page=2)),)),
            ok(comments_url(RID, 5, page=2), _comments(), (BAD,)),
        ],
        _fetch_issue,
        ListingIncomplete,
    ),
    "fetch-503": (
        [
            ok(repo_url(RID), _repo()),
            answer(thread_url("issue", RID, 5), 503, data=BODY_5XX, times=3),
        ],
        _fetch_issue,
        ApiUnavailable,
    ),
    "permissions-transferred": (
        _fetching("issue", _issue(body=MOVED, repository_url=OTHER_URL)),
        _permissions,
        PermissionUnknown,
    ),
    "permissions-thread-json": (
        [
            ok(repo_url(RID), _repo()),
            Exchange(
                "GET",
                thread_url("issue", RID, 5),
                200,
                (("Content-Type", "application/json"),),
                BODY_5XX,
            ),
        ],
        _permissions,
        PermissionUnknown,
    ),
    "permissions-thread-403": (
        [ok(repo_url(RID), _repo()), answer(thread_url("issue", RID, 5), 403, data=BODY_4XX)],
        _permissions,
        ItemDenied,
    ),
    "permissions-collaborators-403": (
        [
            *_fetching("issue", _issue()),
            ok(repo_url(RID), _repo()),
            answer(collaborators_url(RID), 403, data=BODY_4XX),
        ],
        _permissions,
        PermissionUnknown,
    ),
}


@pytest.mark.parametrize("name", FAILURES.keys())
async def test_failure_leaks_nothing(name: str, captured: io.StringIO) -> None:
    exchanges, call, expected = FAILURES[name]
    built = run(_etag(exchanges), settings=_settings(), reads=Reads(token=TOKEN))
    with pytest.raises(expected) as raised:
        await call(built)
    error = raised.value
    for each in _chain(error):
        _clean(str(each), EVERY)
        _clean(repr(each), EVERY)
        _clean(repr(each.args), EVERY)
    if isinstance(error, (*ERRORS, PermissionUnknown, ItemTooLarge, ItemGone)):
        assert error.__cause__ is None
        assert error.__context__ is None
    _clean(captured.getvalue(), EVERY)
    _clean(repr(built.connector), EVERY)


async def test_too_large_leaks_nothing(captured: io.StringIO) -> None:
    exchanges = _etag(_fetching("issue", _issue(), _comments()))
    built = run(exchanges, settings=_settings(), reads=Reads(token=TOKEN), max_item_bytes=300)
    with pytest.raises(ItemTooLarge) as raised:
        await _fetch_issue(built)
    _check_error(raised.value)
    _clean(captured.getvalue(), EVERY)
