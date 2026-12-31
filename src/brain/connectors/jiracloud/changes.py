"""``changes`` for Jira Cloud (M06-12 decision 7).

One call reads one search page (at most 50 issues) of
``project in (<ids>) [AND updated >= "<since>"] ORDER BY updated ASC, key ASC`` at the
checkpoint's token, then the comments of each issue under the per-issue bound. A ``400`` for a
request with a token starts the pass again from the same ``since``, in the same call. Results of a
project that is not configured are left out; an ``updated`` that is not text of the allowed form
raises. No count rule applies: a pass spans several calls and is ordered by update time.

A pass has a last page (M06-22 decision 6): the checkpoint counts its pages, a restart goes on
counting, and past ``MAX_REQUESTS`` pages for each project that is read a call raises, so the
checkpoint stays. Tokens that go round would otherwise never end a pass.

The request budget of a call is 10,100 search and comment requests. Any error raises before a batch
is returned, so the checkpoint never advances past a page that raised.
"""

from __future__ import annotations

from datetime import datetime

from brain.connectors.jiracloud.checkpoint_policy import PassState, dump, next_pass
from brain.connectors.jiracloud.client import Client
from brain.connectors.jiracloud.config import JiraCloudConfig
from brain.connectors.jiracloud.errors import JiraCloudError
from brain.connectors.jiracloud.items import Built, comment_item, issue_item, issue_project_id
from brain.connectors.jiracloud.items_policy import changes_jql
from brain.connectors.jiracloud.listing import (
    ISSUE_FIELDS,
    ISSUE_PAGE,
    OVER_BOUND,
    comments,
    search_page,
)
from brain.connectors.jiracloud.paging_policy import MAX_REQUESTS
from brain.connectors.jiracloud.project_policy import ProjectInfo
from brain.connectors.jiracloud.sync import Tally
from brain.core.connector_api import Change, ChangeBatch, Checkpoint

REQUEST_BUDGET = 10_100


def _change(built: Built) -> Change:
    key = built.change_key
    if key is None:
        raise JiraCloudError("malformed")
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
    client: Client,
    config: JiraCloudConfig,
    projects: list[ProjectInfo],
    state: PassState,
    now: datetime,
) -> tuple[ChangeBatch, Tally]:
    """One batch from ``state``; ``client`` carries the request budget and ``projects`` are those
    that are read."""
    pages = state.pages + 1
    if pages > MAX_REQUESTS * len(projects):
        raise client.fail("listing")
    by_id = {project.id: project for project in projects}
    jql = changes_jql(tuple(p.id for p in projects), state.since)
    token = state.token
    listed = await search_page(
        client, jql, ISSUE_FIELDS, ISSUE_PAGE, token, restartable=token is not None
    )
    if listed is None:  # the token was refused: the pass starts again
        token = None
        listed = await search_page(client, jql, ISSUE_FIELDS, ISSUE_PAGE, None, restartable=False)
    assert listed is not None
    results, following_token = listed
    if following_token is not None and following_token == token:
        raise client.fail("listing")
    tally = Tally()
    found: list[Change] = []
    for result in results:
        project = by_id.get(issue_project_id(result) or "")
        if project is None:
            tally.left_out += 1
            continue
        for change in await _issue_changes(client, project, result, tally):
            if change.external_id not in tally.seen:
                tally.seen.add(change.external_id)
                found.append(change)
    if following_token is None:
        following = next_pass(state, now)
    else:
        following = PassState(state.since, state.pass_start, following_token, pages)
    return ChangeBatch(found, Checkpoint(dump(following)), following_token is None), tally
