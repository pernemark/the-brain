"""``discover`` for Jira Cloud (M06-12 decision 6): each project, issue and comment.

Discover never returns a partial listing: a configured project that is missing, archived or of
another type than ``software`` or ``business`` raises a config error, and any listing that cannot
be read to its end raises (:mod:`listing`), so reconcile deletes nothing. An issue of another
project, or an archived one, is left out and counted; a result with a malformed id or key is
``skipped`` with a reason code; an issue over the per-issue comment bound is listed without its
comments (``comments_over_bound``). Each external id is listed once.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.connectors.jiracloud.client import Client
from brain.connectors.jiracloud.config import JiraCloudConfig
from brain.connectors.jiracloud.items import Built, Skip, comment_item, issue_item, project_item
from brain.connectors.jiracloud.listing import (
    OVER_BOUND,
    ProjectInfo,
    comments,
    issues,
    read_project,
)
from brain.core.connector_api import DiscoveredCollection, DiscoveredItem, Discovery, ItemRef

COMMENTS_OVER_BOUND = "comments_over_bound"
LEFT_OUT = "left_out"
SKIPPED = "skipped"
SYNC_REASONS = frozenset({COMMENTS_OVER_BOUND, LEFT_OUT, SKIPPED})


@dataclass
class Tally:
    """Counts for the connector's log record (reason codes and counts only)."""

    left_out: int = 0
    skipped: int = 0
    over_bound: int = 0
    seen: set[str] = field(default_factory=set)

    def __repr__(self) -> str:
        return f"<Tally {self.left_out} {self.skipped} {self.over_bound}>"


def _entry(built: Built | Skip) -> DiscoveredItem:
    if type(built) is Skip:
        ref = ItemRef(built.external_id, built.path)
        return DiscoveredItem(ref, built.collection_id, "skipped", built.reason)
    assert type(built) is Built
    ref = ItemRef(built.external_id, built.path, built.revision)
    return DiscoveredItem(ref, built.collection_id, "available")


def _add(found: list[DiscoveredItem], tally: Tally, built: Built | Skip) -> bool:
    if built.external_id in tally.seen:
        return False
    tally.seen.add(built.external_id)
    tally.skipped += type(built) is Skip
    found.append(_entry(built))
    return True


async def _project_items(
    client: Client, project: ProjectInfo, found: list[DiscoveredItem], tally: Tally
) -> None:
    _add(found, tally, project_item(project))
    for result in await issues(client, project.id):
        built = issue_item(project, result)
        if built is None:
            tally.left_out += 1
            continue
        if not _add(found, tally, built) or type(built) is Skip:
            continue
        assert type(built) is Built
        listed = await comments(client, built.ident, count_rules=True)
        if listed is OVER_BOUND:
            tally.over_bound += 1
            continue
        for comment in listed:
            _add(found, tally, comment_item(project, built, comment))


async def discover(client: Client, config: JiraCloudConfig) -> tuple[Discovery, Tally]:
    tally = Tally()
    collections: list[DiscoveredCollection] = []
    found: list[DiscoveredItem] = []
    for key in config.projects:
        project = await read_project(client, key)
        built = project_item(project)
        collections.append(DiscoveredCollection(built.collection_id, built.title))
        await _project_items(client, project, found, tally)
    return Discovery(collections, found), tally
