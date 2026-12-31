"""Every item of one repository for ``discover`` (``docs/work/M05-4.md``, ``docs/work/M05-8.md``):
all of them, or an error and none, with the name of the history of its files
(``docs/work/M05-26.md`` decisions 2 and 7). The event loop gets a turn while the items are built,
since a repository can have very many. Nothing is kept between calls.
"""

from __future__ import annotations

import asyncio

from brain.connectors.github import repository_policy as repos
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_items import discovered_git
from brain.connectors.github.git_target_policy import target
from brain.connectors.github.inventory import Repository, RestApi
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.thread_listings import (
    Tally,
    discovered_item,
    repository_threads,
    thread_facts,
)
from brain.connectors.github.tree_listing import BUILT_PER_TURN
from brain.core.connector_api import DiscoveredItem, ItemRef, Source


async def discovered_repository(
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    credentials: GitCredentials,
    repository: Repository,
    tally: Tally,
) -> tuple[list[DiscoveredItem], str | None]:
    """The repository item, the Git part and the threads of ``repository``; and its history, None
    when no file of it is listed from a named one."""
    web = settings.web_origin
    described = repos.describe(repository.record, repository.id, web)
    if described.usable:
        ref = ItemRef(described.external_id, described.path, described.revision)
        items = [DiscoveredItem(ref, described.external_id, "available")]
    else:
        ref = ItemRef(described.external_id, described.path)
        items = [DiscoveredItem(ref, described.external_id, "skipped", repos.NAME_UNUSABLE)]
    git = target(repository.record, repository.id, web)
    listed_git, history = await discovered_git(
        source, client, repository, git, credentials, settings
    )
    items += listed_git
    if described.usable:
        listed = await repository_threads(client, settings, repository)
        tally.add(len(listed))
        for start in range(0, len(listed), BUILT_PER_TURN):
            await asyncio.sleep(0)
            part = listed[start : start + BUILT_PER_TURN]
            items += [discovered_item(thread_facts(described.path, web, t)) for t in part]
    return items, history
