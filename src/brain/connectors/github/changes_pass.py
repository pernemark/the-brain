"""One ``changes`` batch of the whole connector (``docs/work/M05-4.md`` decision 8, as
``docs/work/M05-11.md`` decisions 1 and 2, ``docs/work/M05-19.md`` decisions 2 and 4 and
``docs/work/M05-20.md`` decisions 1 and 2 and ``docs/work/M05-23.md`` decision 4 amend it).

Usable repositories (M05-3's rule) in id order; within one repository, its repository change
(M05-3's form), then its Git part (one checked sync, then, in the next batch, its Git
list), then its thread part (``docs/work/M05-8.md``: its issues and pull requests in number order,
from listings read only when the batch reaches that part). A resume at ``<id>`` (``v3:repo``,
``v3:git``, ``v3:thread``) continues there while ``<id>`` is still a usable repository of the
inventory, else with the first usable repository with a larger id.

- ``v3:repo:<id>``: the Git part of ``<id>`` runs (a sync).
- ``v3:git:<id>:<old>:<new>:<n>``: the Git list for ``(old, new)`` is read again without a sync,
  from the first ``n`` entries on (``n`` 0: from its first entry); when the mirror no longer holds
  both SHAs as commits it reads as ``v3:repo:<id>``. A repository that now has a marker, or has no
  mirror, has an empty Git list.
- either with a ``:full`` suffix (``docs/work/M05-17.md``): the same, with the full Git list.
- ``v3:thread:<id>:<number>``: the Git part of ``<id>`` is done and its threads up to
  ``<number>`` are reported: the thread listings are read again and the threads after
  ``<number>`` reported.

**A batch ends right after a sync** (M05-11 decision 1), whatever its outcome, with
``complete=False``: the Git list of a sync depends on the mirror's head before it, so a page read
again after the mirror moved could not give the same changes (D8). The changes reported before the
sync stay in the batch; nothing that depends on the sync is reported in it. The batch ends at
``v3:git:<id>:<old>:<new>:0`` when the sync gave no marker and ``old`` or ``new`` is a SHA (after
a recovery from an unrelated history ``old`` is ``-``), else at ``v3:thread:<id>:0``. One sync is
one call of ``mirror_sync.sync_checked``, a recovery included, so a batch holds at most one.

**A gone repository** (M05-19) is still listed while its own record answers 404 or 410. The pass
goes over it: a sync that finds it gone ends the batch at ``v3:thread:<id>:0``, and at its threads
it has none. No ``deleted`` is reported; reconcile applies the deletion.

**A denied repository** (M05-23) is still listed while its own record answers 403. The pass goes
over it in the same way, and is ``partial``. The changes of it in the same batch are withdrawn: the
engine would find each of them denied and record a revision that is not fetched again when the
repository is back. A deletion is kept: it needs no read. What an earlier batch reported stays.

**The inventory** is kept between the batches of a pass (``kept_inventory``). A batch that uses what
is kept confirms a repository's entry before it reports the repository, at a ``v3:repo:`` resume
and before the sync of a ``v3:git:`` one. When the entry does not stand it reads the inventory and
goes on from the same position with it.

**The ``:0`` resume** (M05-11 decision 2) is an ordinary ``v3:git:`` resume and adds no reach:
it lists only from ``r<id>`` of a repository still usable in this batch's inventory, both named
SHAs must be commits of that key (else, as above, a sync or an empty list), the list is the
diff of those two commits, decision 6's checks run on what is served, and every item gets that
repository's own evidence. A forged ``:0`` can only pick two commits of the repository's own
history, which reconcile corrects. A batch the engine does not commit after its sync moved the
mirror loses that sync's Git diff until the next reconcile (M05-11 decision 4).

Limits: at most :data:`CHANGES_PER_BATCH` changes of every kind (repository, file, commit and
thread), of these at most :data:`GIT_CHANGES_PER_BATCH` from Git lists (``docs/work/M05-21.md``
decision 7: after a rate limit they are read again, so what they cost must fit one budget; an
applied repository or thread is a replay), and at most :data:`SYNCS_PER_BATCH` syncs (a bound; the
batch ends after the first). A sync starts only while the batch has room for one more change and for
one more sync; otherwise the batch ends at the last reported position (``complete=False``). A pass
that reaches its end is ``complete=True`` at ``v3:start``.

**Chained keys** (``docs/work/M05-12.md``): before a batch is returned, the keys of its changes
from Git lists are chained to each item's last key, and the key of its repository and thread changes
is chosen from the item's entry (``pass_policy.repository_key``, ``docs/work/M05-16.md``): one
``source.known`` read per batch with a change (``change_keys.chain_keys``). A view that cannot
answer fails the call: no batch is returned, never an unchained key.

**A returned repository** (``docs/work/M05-17.md``) is one whose entry in that read is ``deleted``
when the batch reports it. A batch that ends before its Git list ends at the ``:full`` form, as the
item is live once the batch commits. Every later checkpoint of the list keeps the suffix, and so
does a sync started from a ``:full`` resume. A ``:0:full`` resume first reads whether the item is
live now, the only second lookup of a batch; if it is not (a retired collection), the ordinary list
is served and the suffix dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from brain.connectors.github import pass_policy as checkpoints
from brain.connectors.github import repository_policy as repos
from brain.connectors.github.change_keys import chain_keys
from brain.connectors.github.git_auth import GitCredentials
from brain.connectors.github.git_items import GitList, resumed_list, synced_heads
from brain.connectors.github.git_target_policy import target
from brain.connectors.github.inventory import Repository, RestApi
from brain.connectors.github.kept_inventory import BatchInventory, EntryStale, KeptInventory
from brain.connectors.github.pass_policy import Position
from brain.connectors.github.sync_config_policy import SyncSettings
from brain.connectors.github.sync_errors import RepositoryDenied, RepositoryGone
from brain.connectors.github.thread_listings import (
    lists_threads,
    repository_threads,
    thread_change,
    thread_facts,
)
from brain.core.connector_api import (
    MAX_KNOWN_LOOKUP,
    Change,
    ChangeBatch,
    Checkpoint,
    KnownItem,
    Source,
)

CHANGES_PER_BATCH = 500
GIT_CHANGES_PER_BATCH = 100
SYNCS_PER_BATCH = 50
if CHANGES_PER_BATCH > MAX_KNOWN_LOOKUP:  # one lookup holds every id of a batch
    raise RuntimeError("a batch may not hold more ids than one lookup takes")


@dataclass(repr=False)
class _Batch:
    checkpoint: str
    changes: list[Change] = field(default_factory=list)
    syncs: int = 0
    git: list[int] = field(default_factory=list)  # the indexes of the changes from Git lists
    states: list[int] = field(default_factory=list)  # and of the repository and thread changes
    partial: bool = False  # a repository was denied

    def room(self) -> bool:
        return len(self.changes) < CHANGES_PER_BATCH

    def sync_room(self) -> bool:
        return self.room() and self.syncs < SYNCS_PER_BATCH

    def report(self, change: Change, checkpoint: str) -> None:
        self.changes.append(change)
        self.checkpoint = checkpoint

    def report_state(self, change: Change, checkpoint: str) -> None:
        self.states.append(len(self.changes))
        self.report(change, checkpoint)

    def report_git(self, change: Change, checkpoint: str) -> None:
        self.git.append(len(self.changes))
        self.report(change, checkpoint)

    def denied(self, repository_id: int) -> None:
        """Withdraw the changes of a denied repository, but no deletion (module docstring)."""
        self.partial = True
        denied = repos.external_id(repository_id)
        kept = [
            index
            for index, change in enumerate(self.changes)
            if change.collection_id != denied or change.kind == "deleted"
        ]
        moved = {old: new for new, old in enumerate(kept)}
        self.changes = [self.changes[index] for index in kept]
        self.git = [moved[index] for index in self.git if index in moved]
        self.states = [moved[index] for index in self.states if index in moved]


def repository_change(described: repos.Described) -> Change:
    """M05-3's repository change with its base key; ``chain_keys`` gives the reported one."""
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
    inventory: BatchInventory

    async def repository(
        self, batch: _Batch, repository: Repository, resume: Position | None
    ) -> bool:
        """Report ``repository`` into ``batch``; True when the batch is full and stops here."""
        described = repos.describe(repository.record, repository.id, self.settings.web_origin)
        if resume is None:
            if not batch.room():
                return True
            await self.inventory.confirm(repository)
            reached = checkpoints.repo_checkpoint(repository.id)
            batch.report_state(repository_change(described), reached)
        elif resume.kind == "thread":
            return await self.threads(batch, repository, described.path, resume.number)
        elif resume.kind == "repo":
            await self.inventory.confirm(repository)
        if await self.git(batch, repository, resume):
            return True
        return await self.threads(batch, repository, described.path, 0)

    async def git(self, batch: _Batch, repository: Repository, resume: Position | None) -> bool:
        """Report the Git part of ``repository``; True when the batch stops here: it is full, or
        it ran a sync (module docstring)."""
        found = target(repository.record, repository.id, self.settings.web_origin)
        if isinstance(found, str):
            return False
        if resume is not None and resume.kind == "git":
            full = resume.full and (resume.count > 0 or await self.live(repository.id))
            listed = await resumed_list(self.source, found, resume.old, resume.new, full=full)
            if listed is not None:
                return self.git_list(batch, repository.id, listed, resume.count)
            await self.inventory.confirm(repository)
        if not batch.sync_room():
            return True
        batch.syncs += 1
        heads = None
        try:
            heads = await synced_heads(
                self.source, self.client, found, self.credentials, self.settings
            )
        except RepositoryDenied:
            batch.denied(repository.id)
        full = resume is not None and resume.full
        batch.checkpoint = checkpoints.synced_checkpoint(repository.id, heads, full=full)
        return True

    async def live(self, repository_id: int) -> bool:
        """The catalog holds the repository's item and it is not deleted."""
        external_id = repos.external_id(repository_id)
        entry = (await self.source.known.lookup([external_id])).get(external_id)
        return entry is not None and not entry.deleted

    @staticmethod
    def git_list(batch: _Batch, repository_id: int, git: GitList, done: int) -> bool:
        """Report ``git`` after its first ``done`` entries; True when the batch is full."""
        for index, change in enumerate(git.changes[done:], start=done + 1):
            if not batch.room() or len(batch.git) >= GIT_CHANGES_PER_BATCH:
                return True
            reached = checkpoints.git_checkpoint(
                repository_id, git.old, git.new, index, full=git.full
            )
            batch.report_git(change, reached)
        return False

    async def threads(self, batch: _Batch, repository: Repository, full: str, after: int) -> bool:
        """Report the threads of ``repository`` numbered after ``after``; True when the batch is
        full and stops here. The listings are read only when the batch has room; a disabled
        repository has none to read, and one found gone or denied has none."""
        if not lists_threads(repository):
            return False
        if not batch.room():
            return True
        web_origin = self.settings.web_origin
        try:
            listed = await repository_threads(self.client, self.settings, repository)
        except RepositoryGone:
            self.inventory.distrust()
            return False
        except RepositoryDenied:
            batch.denied(repository.id)
            return False
        for thread in listed:
            if thread.id.number <= after:
                continue
            if not batch.room():
                return True
            reached = checkpoints.thread_checkpoint(repository.id, thread.id.number)
            batch.report_state(thread_change(thread_facts(full, web_origin, thread)), reached)
        return False


async def changes_batch(
    source: Source,
    client: RestApi,
    settings: SyncSettings,
    credentials: GitCredentials,
    checkpoint: Checkpoint | None,
    kept: KeptInventory,
) -> ChangeBatch:
    """One batch of the pass from ``checkpoint`` (module docstring)."""
    position = checkpoints.parse(None if checkpoint is None else checkpoint.value)
    start = position.kind == "start"
    usable = BatchInventory(source, client, settings, kept, start=start)
    batch = _Batch(checkpoints.checkpoint_of(position))
    work = _Pass(source, client, settings, credentials, usable)
    lowest = position.repository_id  # 0 at the start
    reached, complete = checkpoints.START, True
    while (repository := await usable.at(lowest)) is not None:
        resume = position if repository.id == position.repository_id else None
        try:
            stops = await work.repository(batch, repository, resume)
        except EntryStale:  # nothing of it is reported: again, from the inventory read now
            continue
        if stops:
            reached, complete = batch.checkpoint, False
            break
        lowest = repository.id + 1
    entries: dict[str, KnownItem] = {}
    changes = await chain_keys(source.known, batch.changes, batch.git, batch.states, entries)
    ends = checkpoints.parse(reached)
    if ends.kind != "start":
        entry = entries.get(repos.external_id(ends.repository_id))
        reached = checkpoints.returned_checkpoint(reached, entry)
    if complete:
        kept.drop()
    return ChangeBatch(changes, Checkpoint(reached), complete, partial=batch.partial)
