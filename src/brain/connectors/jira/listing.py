"""Complete Jira listings: configured projects, a project's issues, an issue's comments.

M06-6 decision 7.

Every listing is paged by offset (:mod:`paging_policy`) and read to its end, or it raises: a
partial listing would make reconcile delete live items. The search and comment listings follow
the count rules of discover:

- a ``total`` that grows between pages is accepted (new entries sort at the end);
- a ``total`` that falls restarts the listing from ``startAt`` 0;
- at the end, the number of distinct raw ``id`` values (the JSON text of the ``id`` field) of every
  result read, taken before any per-result check or skip, must equal the last ``total``, else the
  listing restarts; a result with no ``id`` is a malformed page;
- a listing gets one restart in total, whichever rule triggers it; the next trigger raises.

``changes`` reads search and comment pages without the count rules (a pass spans several calls).
An issue's comments are bounded per issue, the same in ``discover`` and ``changes``: a ``total``
above 10,000, or a listing that would need more than 200 requests, gives no comment items
(:data:`OVER_BOUND`); the issue is still listed.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from brain.connectors.jira.client import Client, Query
from brain.connectors.jira.errors import JiraConfigError, JiraError
from brain.connectors.jira.items_policy import discover_jql, numeric_id
from brain.connectors.jira.paging_policy import (
    MAX_ENTRIES,
    MAX_REQUESTS,
    Page,
    PageRefused,
    offset_page,
)

PROJECT_TYPES = ("software", "business")
ISSUE_PAGE = 50
COMMENT_PAGE = 100
MAX_COMMENTS = 10_000
MAX_COMMENT_REQUESTS = 200
ISSUE_FIELDS = (
    "project,archived,summary,issuetype,status,priority,resolution,labels,components,"
    "fixVersions,created,updated,duedate,description,reporter,assignee,issuelinks,parent,subtasks"
)
OVER_BOUND = None


class Restart(Exception):
    """A count rule asks for the listing to be read again from ``startAt`` 0."""


@dataclass(frozen=True, repr=False)
class ProjectInfo:
    id: str
    key: str
    body: dict[str, object]

    def __repr__(self) -> str:
        return "<ProjectInfo>"


def checked_project(body: object, key: str | None) -> ProjectInfo | None:
    """The project of ``body`` when it is a synced project (type ``software`` or ``business``, not
    archived, numeric id, and the key ``key`` when given), else None."""
    if type(body) is not dict:
        return None
    ident = numeric_id(body.get("id"))
    found = body.get("key")
    if ident is None or type(found) is not str or not found or (key is not None and found != key):
        return None
    if body.get("projectTypeKey") not in PROJECT_TYPES or body.get("archived") is not False:
        return None
    return ProjectInfo(ident, found, body)


async def read_project(client: Client, key: str) -> ProjectInfo:
    """The configured project ``key``; a missing, archived or unsupported one is a config error."""
    body = await client.get(("project", key), project=True)
    project = checked_project(body, key)
    if project is None:
        raise JiraConfigError("project")
    return project


async def page(
    client: Client, parts: tuple[str, ...], query: Query, start: int, key: str, size: int
) -> Page:
    asked = (*query, ("startAt", str(start)), ("maxResults", str(size)))
    body = await client.get(parts, asked)
    refused = False
    try:
        return offset_page(body, start, key)
    except PageRefused:
        refused = True
    assert refused
    raise client.fail("malformed") from None


def raw_id(result: object) -> str:
    """The JSON text of a result's ``id``; a result without one is a malformed page."""
    if type(result) is not dict or "id" not in result:
        raise PageRefused("a result has no id")
    return json.dumps(result["id"], sort_keys=True)


@dataclass(repr=False)
class Counted:
    """One pass of a counted listing."""

    results: list[dict[str, object]]
    seen: set[str]
    total: int | None = None

    def __repr__(self) -> str:
        return f"<Counted {len(self.results)} results>"


def _count(counted: Counted, current: Page) -> None:
    if counted.total is not None and current.total is not None and current.total < counted.total:
        raise Restart
    if current.total is not None:
        counted.total = current.total
    for result in current.entries:
        counted.seen.add(raw_id(result))
        assert type(result) is dict
        counted.results.append(result)


async def _issue_pass(client: Client, project_id: str) -> list[dict[str, object]]:
    counted = Counted([], set())
    query = (("jql", discover_jql(project_id)), ("fields", ISSUE_FIELDS))
    start = requests = 0
    while True:
        requests += 1
        if requests > MAX_REQUESTS:
            raise JiraError("listing")
        current = await page(client, ("search",), query, start, "issues", ISSUE_PAGE)
        _count(counted, current)
        if len(counted.results) > MAX_ENTRIES:
            raise JiraError("listing")
        if current.last:
            break
        start = current.next_start
    if counted.total is None or len(counted.seen) != counted.total:
        raise Restart
    return counted.results


async def with_one_restart[T](client: Client, run: Callable[[], Awaitable[T]]) -> T:
    """``run()`` with one restart in total; the next trigger raises the listing error."""
    restarted = False
    while True:
        malformed = False
        try:
            return await run()
        except Restart:
            if restarted:
                raise client.fail("listing") from None
            restarted = True
        except PageRefused:
            malformed = True
        if malformed:
            raise client.fail("malformed") from None


async def issues(client: Client, project_id: str) -> list[dict[str, object]]:
    """Every search result of the project, under the count rules (duplicates kept)."""
    return await with_one_restart(client, lambda: _issue_pass(client, project_id))


async def _comment_pass(client: Client, issue_id: str, counted_rules: bool) -> list[object] | None:
    counted = Counted([], set())
    query = (("orderBy", "created"),)
    start = requests = 0
    while True:
        requests += 1
        if requests > MAX_COMMENT_REQUESTS:
            return OVER_BOUND
        parts = ("issue", issue_id, "comment")
        current = await page(client, parts, query, start, "comments", COMMENT_PAGE)
        if current.total is not None and current.total > MAX_COMMENTS:
            return OVER_BOUND
        if counted_rules:
            _count(counted, current)
        else:
            counted.results.extend(r for r in current.entries if type(r) is dict)
        if current.last:
            break
        start = current.next_start
    if counted_rules and (counted.total is None or len(counted.seen) != counted.total):
        raise Restart
    return list(counted.results)


async def comments(client: Client, issue_id: str, *, count_rules: bool) -> list[object] | None:
    """The issue's comments, or :data:`OVER_BOUND` (None) past the per-issue bound."""
    if not count_rules:
        return await _comment_pass(client, issue_id, False)
    return await with_one_restart(client, lambda: _comment_pass(client, issue_id, True))
