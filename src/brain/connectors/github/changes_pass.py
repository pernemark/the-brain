"""One ``changes`` batch of the whole connector (``docs/work/M05-4.md`` decision 8).

Usable repositories (M05-3's rule) in id order; within one repository, its repository change
(M05-3's form and key), then its Git part (one checked sync, then its Git list), then its thread
part (``docs/work/M05-8.md``: its issues and pull requests in number order, from listings read only
when the batch reaches that part). A resume at ``<id>`` (``v3:repo``, ``v3:git``, ``v3:thread``)
continues there while ``<id>`` is still a usable repository of the inventory, else with the first
usable repository with a larger id.

- ``v3:repo:<id>``: the Git part of ``<id>`` runs (a sync).
- ``v3:git:<id>:<old>:<new>:<n>``: the Git list for ``(old, new)`` is read again without a sync,
  from the first ``n`` entries on; when the mirror no longer holds both SHAs as commits it reads
  as ``v3:repo:<id>``. A repository that now has a marker has an empty Git list.
- ``v3:thread:<id>:<number>``: the Git part of ``<id>`` is done and its threads up to
  ``<number>`` are reported: the thread listings are read again and the threads after
  ``<number>`` reported.

Limits: at most :data:`CHANGES_PER_BATCH` changes of every kind (repository, file, commit and
thread), and at most
:data:`SYNCS_PER_BATCH` syncs. A sync starts only while the batch has room for one more change and
for one more sync; otherwise the batch ends at the last reported position (``complete=False``).
A pass that reaches its end is ``complete=True`` at ``v3:start``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.connectors.github import pass_policy as checkpoints
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_items import GitList, resumed_list, synced_list
from brain.connectors.github.git_target_policy import GitTarget, target
from brain.connectors.github.inventory import Repository, RestApi, inventory
from brain.connectors.github.pass_policy import Position
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.thread_listings import (
    lists_threads,
    repository_threads,
    thread_change,
    thread_facts,
)
from brain.core.connector_api import Change, ChangeBatch, Checkpoint, Source

CHANGES_PER_BATCH = 500
SYNCS_PER_BATCH = 50


@dataclass(repr=False)
class _Batch:
    checkpoint: str
    changes: list[Change] = field(default_factory=list)
    syncs: int = 0

    def room(self) -> bool:
        return len(self.changes) < CHANGES_PER_BATCH

    def sync_room(self) -> bool:
        return self.room() and self.syncs < SYNCS_PER_BATCH

    def report(self, change: Change, checkpoint: str) -> None:
        self.changes.append(change)
        self.checkpoint = checkpoint


def repository_change(described: repos.Described) -> Change:
    """M05-3's repository change (its form and key, unchanged)."""
    return Change(
        kind="added",
        external_id=described.external_id,
        change_key=f"{described.external_id}:{described.revision}",
        path=described.path,
        source_revision=described.revision,
        title=described.label,
        collection_id=described.external_id,
    )


@dataclass(frozen=True, repr=False)
class _Pass:
    source: Source
    client: RestApi
    settings: SyncSettings
    credentials: GitCredentials

    async def git_list(
        self, batch: _Batch, found: GitTarget, resume: Position | None
    ) -> tuple[GitList, int] | None:
        """The Git list to report from, and how many of its entries are already reported;
        None when the batch has no room for the sync it needs."""
        if resume is not None and resume.kind == "git":
            listed = await resumed_list(self.source, found, resume.old, resume.new)
            if listed is not None:
                return listed, resume.count
        if not batch.sync_room():
            return None
        batch.syncs += 1
        return await synced_list(self.source, self.client, found, self.credentials), 0

    async def repository(
        self, batch: _Batch, repository: Repository, resume: Position | None
    ) -> bool:
        """Report ``repository`` into ``batch``; True when the batch is full and stops here."""
        described = repos.describe(repository.record, repository.id, self.settings.web_origin)
        if resume is None:
            if not batch.room():
                return True
            batch.report(repository_change(described), checkpoints.repo_checkpoint(repository.id))
        if resume is not None and resume.kind == "thread":
            return await self.threads(batch, repository, described.path, resume.number)
        if await self.git(batch, repository, resume):
            return True
        return await self.threads(batch, repository, described.path, 0)

    async def git(self, batch: _Batch, repository: Repository, resume: Position | None) -> bool:
        """Report the Git part of ``repository``; True when the batch is full and stops here."""
        found = target(repository.record, repository.id, self.settings.web_origin)
        if isinstance(found, str):
            return False
        listed = await self.git_list(batch, found, resume)
        if listed is None:
            return True
        git, done = listed
        for index, change in enumerate(git.changes[done:], start=done + 1):
            if not batch.room():
                return True
            reached = checkpoints.git_checkpoint(repository.id, git.old, git.new, index)
            batch.report(change, reached)
        return False

    async def threads(self, batch: _Batch, repository: Repository, full: str, after: int) -> bool:
        """Report the threads of ``repository`` numbered after ``after``; True when the batch is
        full and stops here. The listings are read only when the batch has room; a disabled
        repository has none to read."""
        if not lists_threads(repository):
            return False
        if not batch.room():
            return True
        web_origin = self.settings.web_origin
        for thread in await repository_threads(self.client, repository):
            if thread.id.number <= after:
                continue
            if not batch.room():
                return True
            reached = checkpoints.thread_checkpoint(repository.id, thread.id.number)
            batch.report(thread_change(thread_facts(full, web_origin, thread)), reached)
        return False


async def changes_batch(
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    credentials: GitCredentials,
    checkpoint: Checkpoint | None,
) -> ChangeBatch:
    """One batch of the pass from ``checkpoint`` (module docstring)."""
    position = checkpoints.parse(None if checkpoint is None else checkpoint.value)
    found = await inventory(client, settings)
    usable = sorted(
        (
            repository
            for repository in found
            if repos.describe(repository.record, repository.id, settings.web_origin).usable
        ),
        key=lambda repository: repository.id,
    )
    batch = _Batch(checkpoints.checkpoint_of(position))
    work = _Pass(source, client, settings, credentials)
    for repository in usable:
        resume: Position | None = None
        if position.kind != "start":
            if repository.id < position.repository_id:
                continue
            if repository.id == position.repository_id:
                resume = position
        if await work.repository(batch, repository, resume):
            return ChangeBatch(batch.changes, Checkpoint(batch.checkpoint), False)
    return ChangeBatch(batch.changes, Checkpoint(checkpoints.START), True)
