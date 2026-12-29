"""Jira Cloud listings: configured projects, a project's issues, an issue's comments.

**Issues** (decision 6): ``/search/jql`` pages by an opaque ``nextPageToken`` and gives no total.
A project is read twice, ``ORDER BY created ASC, key ASC``: first with the fields of an item, then
the ids only. An id that only the second listing has is read on its own and added. A page with
``warnings``, a token seen before, a page that is not last without a token, and an id that comes
with two keys raise: a partial listing would make reconcile delete live items.

**Comments** have a total and follow the count rules of the self-hosted connector (M06-6 decision
7): pages by offset, one restart when the total falls or the distinct ids do not add up, and no
comment items for an issue above 10,000 comments or 200 requests (:data:`OVER_BOUND`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from brain.connectors.jiracloud.client import Client, Query
from brain.connectors.jiracloud.errors import JiraCloudConfigError, JiraCloudError
from brain.connectors.jiracloud.items_policy import discover_jql, numeric_id
from brain.connectors.jiracloud.paging_policy import (
    MAX_ENTRIES,
    MAX_REQUESTS,
    Page,
    PageRefused,
    offset_page,
    token_page,
)

PROJECT_TYPES = ("software", "business")
PROJECT_STYLE = "classic"  # company-managed; a team-managed project is not read
ISSUE_PAGE = 50
ID_PAGE = 1000
COMMENT_PAGE = 100
MAX_COMMENTS = 10_000
MAX_COMMENT_REQUESTS = 200
ISSUE_FIELDS = (
    "project,summary,issuetype,status,priority,resolution,labels,components,"
    "fixVersions,created,updated,duedate,description,reporter,assignee,issuelinks,parent,"
    "subtasks,archived"
)
OVER_BOUND = None


class Restart(Exception):
    """A count rule asks for the comment listing to be read again from ``startAt`` 0."""


@dataclass(frozen=True, repr=False)
class ProjectInfo:
    id: str
    key: str
    body: dict[str, object]

    def __repr__(self) -> str:
        return "<ProjectInfo>"


def checked_project(body: object, key: str | None) -> ProjectInfo | None:
    """The project of ``body`` when it is a synced project (company-managed, type ``software`` or
    ``business``, neither archived nor deleted, numeric id, the key ``key`` when given)."""
    if type(body) is not dict:
        return None
    ident = numeric_id(body.get("id"))
    found = body.get("key")
    if ident is None or type(found) is not str or not found or (key is not None and found != key):
        return None
    if body.get("projectTypeKey") not in PROJECT_TYPES or body.get("style") != PROJECT_STYLE:
        return None
    # The documented example of a live project has neither field.
    if body.get("archived", False) is not False or body.get("deleted", False) is not False:
        return None
    return ProjectInfo(ident, found, body)


async def read_project(client: Client, key: str) -> ProjectInfo:
    """The configured project ``key``; a missing, archived or unsupported one is a config error."""
    body = await client.get(("project", key), project=True)
    project = checked_project(body, key)
    if project is None:
        raise JiraCloudConfigError("project")
    return project


async def search_page(
    client: Client, jql: str, fields: str, size: int, token: str | None, *, restartable: bool
) -> tuple[list[dict[str, object]], str | None] | None:
    """One checked page: its issues and the next token (None: the last page). None only with
    ``restartable``, for the 400 that refuses a token."""
    query: Query = (("jql", jql), ("fields", fields), ("maxResults", str(size)))
    if token is not None:
        query = (*query, ("nextPageToken", token))
    body = await client.get(("search", "jql"), query, restartable=restartable)
    if body is None:
        return None
    refused = False
    try:
        return token_page(body)
    except PageRefused:
        refused = True
    assert refused
    raise client.fail("malformed") from None


def _known(seen: dict[str, object], result: dict[str, object]) -> bool:
    """Whether the result's id was listed before; raise when it came with another key."""
    ident = json.dumps(result.get("id"), sort_keys=True)
    key = result.get("key")
    if ident not in seen:
        seen[ident] = key
        return False
    if key is not None and seen[ident] is not None and seen[ident] != key:
        raise JiraCloudError("listing")
    return True


async def _pages(client: Client, jql: str, fields: str, size: int) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    tokens: set[str] = set()
    token: str | None = None
    for _ in range(MAX_REQUESTS):
        listed = await search_page(client, jql, fields, size, token, restartable=False)
        assert listed is not None
        results, token = listed
        found.extend(results)
        if len(found) > MAX_ENTRIES:
            raise client.fail("listing")
        if token is None:
            return found
        if token in tokens:
            raise client.fail("listing")
        tokens.add(token)
    raise client.fail("listing")


async def issues(client: Client, project_id: str) -> list[dict[str, object]]:
    """Every issue of the project, each id once, from both listings."""
    jql = discover_jql(project_id)
    seen: dict[str, object] = {}
    found = [r for r in await _pages(client, jql, ISSUE_FIELDS, ISSUE_PAGE) if not _known(seen, r)]
    for result in await _pages(client, jql, "id", ID_PAGE):
        if _known(seen, result):
            continue
        ident = numeric_id(result.get("id"))
        if ident is None:
            continue  # no such id is requested; the first listing records one as skipped
        late = await _late_issue(client, ident)
        if late is not None:
            found.append(late)
    return found


async def _late_issue(client: Client, ident: str) -> dict[str, object] | None:
    """An issue only the second listing has, read on its own; None when it is gone meanwhile."""
    body = await client.get(("issue", ident), (("fields", ISSUE_FIELDS),), gone=True)
    if body is None:
        return None
    if type(body) is not dict or body.get("id") != ident:
        raise client.fail("malformed")
    return body


def raw_id(result: object) -> str:
    """The JSON text of a result's ``id``; a result without one is a malformed page."""
    if type(result) is not dict or "id" not in result:
        raise PageRefused("a result has no id")
    return json.dumps(result["id"], sort_keys=True)


async def _comment_page(client: Client, issue_id: str, start: int) -> Page:
    query = (("orderBy", "created"), ("startAt", str(start)), ("maxResults", str(COMMENT_PAGE)))
    body = await client.get(("issue", issue_id, "comment"), query)
    refused = False
    try:
        return offset_page(body, start, "comments")
    except PageRefused:
        refused = True
    assert refused
    raise client.fail("malformed") from None


async def _comment_pass(client: Client, issue_id: str, counted: bool) -> list[object] | None:
    found: list[object] = []
    seen: set[str] = set()
    total: int | None = None
    start = requests = 0
    while True:
        requests += 1
        if requests > MAX_COMMENT_REQUESTS:
            return OVER_BOUND
        current = await _comment_page(client, issue_id, start)
        if current.total is not None:
            if current.total > MAX_COMMENTS:
                return OVER_BOUND
            if counted and total is not None and current.total < total:
                raise Restart
            total = current.total
        for result in current.entries:
            if counted:
                seen.add(raw_id(result))
            if type(result) is dict:
                found.append(result)
        if current.last:
            break
        start = current.next_start
    if counted and (total is None or len(seen) != total):
        raise Restart
    return found


async def comments(client: Client, issue_id: str, *, count_rules: bool) -> list[object] | None:
    """The issue's comments, or :data:`OVER_BOUND` (None) past the per-issue bound."""
    restarted = False
    while True:
        malformed = False
        try:
            return await _comment_pass(client, issue_id, count_rules)
        except Restart:
            if restarted:
                raise client.fail("listing") from None
            restarted = True
        except PageRefused:
            malformed = True
        if malformed:
            raise client.fail("malformed") from None
