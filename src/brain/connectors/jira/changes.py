"""``changes`` for Jira (M06-6 decision 7).

One call reads one search page (at most 50 issues) of
``project in (<ids>) [AND updated >= "<since>"] ORDER BY updated ASC, key ASC`` at the
checkpoint's offset, then the comments of each issue under the per-issue bound. Each changed issue
yields its own change and one for each of its comments, with the collection id ``discover``
gives. Results of a project that is not configured are left out; a malformed id is left out; an
``updated`` that is not text of the allowed form raises. No count rule applies: a pass spans
several calls and is ordered by update time, so a ``total`` that grows or falls is normal.

The offset of a checkpoint can be at or past the end of the search, when issues were deleted,
moved or hidden between two batches. The pass then starts again in the same call, from offset 0
with the same ``since`` and the same ``pass_start`` (M06-25). A search that shrank but still holds
more than the offset moves unread issues up past it, and nothing shows that: what the next pass
does not read again (changed more than 36 hours before this pass began) comes with a reconcile.

The request budget of a call is 10,100 search and comment requests (the configured projects' id
reads are not counted, at most 1,000): 2 search pages (the second after such a restart) and 50
issues of at most 200 comment requests each is 10,002, so the per-issue bound always stops first.
Past the budget the call raises and the checkpoint is kept. Any error raises before a batch is
returned, so the checkpoint never advances past a page that raised.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.jira.checkpoint_policy import MAX_START, PassState, dump, next_pass
from brain.connectors.jira.client import Client
from brain.connectors.jira.config import JiraConfig
from brain.connectors.jira.errors import JiraError
from brain.connectors.jira.items import Built, comment_item, issue_item, issue_project_id
from brain.connectors.jira.items_policy import changes_jql
from brain.connectors.jira.listing import (
    COMMENT_PAGE,
    ISSUE_FIELDS,
    ISSUE_PAGE,
    MAX_COMMENT_REQUESTS,
    OVER_BOUND,
    ProjectInfo,
    changes_page,
    comments,
    read_project,
)
from brain.connectors.jira.sync import Tally
from brain.core.connector_api import Change, ChangeBatch, Checkpoint

REQUEST_BUDGET = 10_100

assert 2 + ISSUE_PAGE * MAX_COMMENT_REQUESTS <= REQUEST_BUDGET
assert COMMENT_PAGE == 100


def _change(built: Built) -> Change:
    key = built.change_key
    if key is None:
        raise JiraError("malformed")
    return Change(
        "changed",
        built.external_id,
        key,
        path=built.path,
        source_revision=built.revision,
        title=built.title,
        collection_id=built.collection_id,
    )


async def _issue_changes(
    client: Client, project: ProjectInfo, result: dict[str, object], tally: Tally
) -> list[Change]:
    built = issue_item(project, result)
    if type(built) is not Built:
        tally.skipped += built is not None
        tally.left_out += built is None
        return []
    found = [_change(built)]
    listed = await comments(client, built.ident, count_rules=False)
    if listed is OVER_BOUND:
        tally.over_bound += 1
        return found
    for comment in listed:
        entry = comment_item(project, built, comment)
        if type(entry) is Built:
            found.append(_change(entry))
        else:
            tally.skipped += 1
    return found


async def changes(
    projects_client: Client, client: Client, config: JiraConfig, state: PassState, now: datetime
) -> tuple[ChangeBatch, Tally]:
    """One batch from ``state``; ``client`` carries the request budget."""
    projects = [await read_project(projects_client, key) for key in config.projects]
    by_id = {project.id: project for project in projects}
    query = (
        ("jql", changes_jql(tuple(p.id for p in projects), state.since)),
        ("fields", ISSUE_FIELDS),
    )
    current = await changes_page(client, query, state.start)
    tally = Tally()
    found: list[Change] = []
    for result in current.entries:
        project = by_id.get(issue_project_id(result) or "") if type(result) is dict else None
        if project is None or type(result) is not dict:
            tally.left_out += 1
            continue
        for change in await _issue_changes(client, project, result, tally):
            if change.external_id not in tally.seen:
                tally.seen.add(change.external_id)
                found.append(change)
    if current.last:
        following = next_pass(state, now)
    elif current.next_start > MAX_START:
        raise JiraError("listing")
    else:
        following = PassState(state.since, state.pass_start, current.next_start)
    return ChangeBatch(found, Checkpoint(dump(following)), current.last), tally
