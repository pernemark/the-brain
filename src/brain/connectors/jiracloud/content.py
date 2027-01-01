"""``fetch`` for Jira Cloud (M06-6 decisions 9 and 10): one project, issue or comment as an item.

The item is read with the clock taken before the read (``fetched_at``). Its content is built by
:mod:`content_policy` from its own allow-listed fields; the canonical link is built from
``base_url`` only, never from a response's ``self``.

Gone: a 404 or 410 on the item's own read, a project that is no longer configured or not read
here (:mod:`project_policy`), an archived issue, and an issue moved to a project that is not
configured. A project answer that is unknown raises and deletes nothing. A
comment is read through its issue's own comment resource, the issue named by the key in the
item's path (``<project key>/<issue key>/comment-<id>``): a comment of another issue answers 404
there and is gone. Content above ``max_item_bytes`` is ``ItemTooLarge``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from brain.connectors.jiracloud.client import Client
from brain.connectors.jiracloud.config import JiraCloudConfig
from brain.connectors.jiracloud.content_policy import MEDIA_TYPE
from brain.connectors.jiracloud.errors import JiraCloudError
from brain.connectors.jiracloud.items import Built, comment_item, issue_item, project_item
from brain.connectors.jiracloud.items_policy import (
    comment_url,
    issue_url,
    numeric_id,
    parse_ref,
    project_url,
)
from brain.connectors.jiracloud.listing import ISSUE_FIELDS
from brain.connectors.jiracloud.project_policy import NotReadProject, ProjectInfo, checked_project
from brain.core.connector_api import FetchedItem, ItemGone, ItemRef, ItemTooLarge, SeenItem

Clock = Callable[[], datetime]


def _gone() -> ItemGone:
    return ItemGone("the Jira item is gone or no longer synced")


def _dict(value: object) -> dict[str, object]:
    return value if type(value) is dict else {}


def _answer(found: ProjectInfo | NotReadProject | None) -> ProjectInfo | NotReadProject:
    if found is None:
        raise JiraCloudError("project")  # unknown: an error, never gone
    return found


def _read_here(project: ProjectInfo | NotReadProject) -> ProjectInfo:
    if isinstance(project, NotReadProject):
        raise _gone()
    return project


async def _project(client: Client, config: JiraCloudConfig, project_id: str) -> ProjectInfo:
    body = await client.get(("project", project_id), item=True)
    project = _answer(checked_project(body, None, project_id))
    if project.key not in config.projects:
        raise _gone()
    return _read_here(project)


async def _project_of_issue(
    client: Client, config: JiraCloudConfig, body: dict[str, object]
) -> ProjectInfo:
    """The configured project the issue ``body`` is in now; an issue moved out is gone."""
    key = _dict(_dict(body.get("fields")).get("project")).get("key")
    if type(key) is not str or key not in config.projects:
        raise _gone()
    body_project = await client.get(("project", key), item=True)
    return _read_here(_answer(checked_project(body_project, key)))


async def _issue(
    client: Client, config: JiraCloudConfig, issue: str
) -> tuple[ProjectInfo, dict[str, object], Built]:
    body = _dict(await client.get(("issue", issue), (("fields", ISSUE_FIELDS),), item=True))
    project = await _project_of_issue(client, config, body)
    built = issue_item(project, body)
    if built is None:
        raise _gone()  # archived, or its project id is not the configured project's
    if type(built) is not Built:
        raise JiraCloudError("malformed")
    return project, body, built


def _item(built: Built, ref: ItemRef, url: str, at: datetime, limit: int) -> FetchedItem:
    if len(built.content) > limit:
        seen = SeenItem(built.external_id, built.path, built.revision, built.title, url)
        raise ItemTooLarge("the Jira item is larger than the limit", seen=seen)
    return FetchedItem(
        ref=ItemRef(ref.external_id, built.path, built.revision),
        source_revision=built.revision,
        content=built.content,
        media_type=MEDIA_TYPE,
        title=built.title,
        path=built.path,
        canonical_url=url,
        owner=None,
        fetched_at=at,
    )


async def fetch(
    client: Client, config: JiraCloudConfig, ref: ItemRef, clock: Clock, limit: int
) -> FetchedItem:
    parsed = parse_ref(ref.external_id, ref.path)
    if parsed is None:
        raise JiraCloudError("ref")
    kind, ident, issue_key = parsed
    at = clock()
    if kind == "project":
        project = await _project(client, config, ident)
        url = project_url(config.site, project.key)
        return _item(project_item(project), ref, url, at, limit)
    if kind == "issue":
        _, _, built = await _issue(client, config, ident)
        if built.ident != ident:
            raise _gone()
        return _item(built, ref, issue_url(config.site, built.issue_key), at, limit)
    assert issue_key is not None
    project, _, issue = await _issue(client, config, issue_key)
    comment = await client.get(("issue", issue.ident, "comment", ident), item=True)
    if numeric_id(_dict(comment).get("id")) != ident:
        raise _gone()
    made = comment_item(project, issue, comment)
    if type(made) is not Built:
        raise JiraCloudError("malformed")
    url = comment_url(config.site, made.issue_key, ident)
    return _item(made, ref, url, at, limit)
