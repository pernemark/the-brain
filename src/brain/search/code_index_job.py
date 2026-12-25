"""The ``code_index`` pipeline job: Zoekt holds each repository's current files (M08-5).

Level-triggered and idempotent (``brain.core.job_registry``): for every repository of the source it
asks whether an archive of the catalog's current files would hold what the newest manifest holds,
and whether Zoekt serves that, completely, or its request is the pending one. A request for anything
else, left for instance by a job that lost its session, is accepted beside neither. If not, it
writes a new archive to the indexer's spool (M08-14, M08-15, M12-78). A shard that is older than
the catalog or missing, whatever the reason, is replaced by the next run. Until then its files map
to revisions that are no longer current, which ``verify_hits`` drops.

A request to remove a repository is never replaced (M08-31 decision 4): the archive that would
take its place can be one that the indexer cannot use, and the older shard, with the text of a
purged file, would stay. The first job after the indexer has taken it archives the repository.

What a job sees of the newest manifest is recorded (``code_index_state``, M08-31): how many jobs in
a row found its archive taken and Zoekt without it, which is also logged, and whether an archive
still waited. From the second such job on, the same files are archived once a day, not at every run.

The manifest is written before its archive reaches the spool, and both while the source's row is
held, so that it cannot go. The purge (``code_purge``, M12-6) takes the source's code lock, so no
job spools a file of a catalog it read before the purge. This module decides nothing about access:
the index holds the files of every live asset, whoever may see it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from brain.core.engine_env import Env
from brain.core.git_mirror import Mirror, open_for_read
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.search import code_index_state, index_ledger, index_locks
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search import zoekt_query_policy as query
from brain.search.code_archive import holds_exactly, write_archive
from brain.search.code_index_state import Newest, Seen
from brain.search.code_items_policy import CodeFile
from brain.search.code_spool import Spool
from brain.search.zoekt_client import ZoektClient

JOB_KIND = "code_index"
JOB_AFTER = AFTER_RUN

logger = logging.getLogger("brain.search.code_index_job")


@dataclass(frozen=True, repr=False)
class _Repository:
    """One repository of a job. ``served`` is the snapshots Zoekt has of it, ``pending`` the
    requests the spool held for it when the job began."""

    env: Env
    conn: manifest.Conn
    spool: Spool
    source_id: UUID
    key: str
    newest: Newest | None  # the newest manifest, as the last job left it
    served: frozenset[str]
    complete: bool  # the shards hold the files of the newest manifest, and nothing else
    listed: bool
    pending: frozenset[str]
    force: bool  # archive again, even what Zoekt already serves (a reindex)

    @property
    def name(self) -> str:
        return query.repository_name(self.source_id, self.key)

    def _nothing_else_waits(self, snapshot: str) -> bool:
        """No request was seen but, at most, the archive of ``snapshot``. Any other one would be
        indexed after what is accepted here."""
        return self.pending <= {f"{snapshot}.tar"}

    async def is_done(self, files: list[CodeFile]) -> bool:
        """Whether ``files`` are what Zoekt serves, all of them, and the newest manifest
        describes, and no other request waits."""
        snapshot = items.snapshot_id(files)
        if not self._nothing_else_waits(snapshot):
            return False
        if self.served != {snapshot} or not self.complete:
            return False
        return await manifest.is_newest(self.conn, self.source_id, self.key, snapshot, files)

    async def is_unchanged(
        self, mirror: Mirror, files: list[CodeFile], max_bytes: int, *, paused: bool
    ) -> bool:
        """Whether an archive of ``files`` would be the newest manifest's, and that is served,
        waits to be indexed or is ``paused``. No archive is made to know it, and as few blobs as
        can be are read."""
        newest = await manifest.newest_rows(self.conn, self.source_id, self.key)
        if newest is None:
            return False
        snapshot, rows = newest
        if not self._nothing_else_waits(snapshot):
            return False
        served = self.served == {snapshot} and self.complete
        if not (self.pending or served or paused):
            return False
        if not rows <= {file.row for file in files}:
            return False
        return await holds_exactly(mirror, files, snapshot, rows, max_bytes)

    async def update(self) -> None:
        if "delete" in self.pending:
            await self._leave_removal()
            return
        seen = self._seen()
        files = await manifest.live_files(self.conn, self.source_id, self.key)
        settings = self.env.settings
        max_bytes = min(items.MAX_INDEXED_FILE_BYTES, settings.max_item_bytes)
        mirror = await open_for_read(settings, self.source_id, self.key) if files else None
        if mirror is None:
            await self._remove()
            return
        # The archive of an unchanged repository is not made: that would read every blob.
        paused = self.newest is not None and self.newest.pauses(seen.unserved)
        if not self.force and await self.is_unchanged(mirror, files, max_bytes, paused=paused):
            await self._note(seen)
            return
        with self.spool.draft(self.name) as draft:
            held = await write_archive(mirror, files, draft.file, max_bytes)
            if held and (self.force or not await self.is_done(held)):
                await draft.sync()
                snapshot = items.snapshot_id(held)
                key = (self.source_id, self.key, snapshot)
                # Another snapshot than the newest begins anew, also one used before.
                same = self.newest is not None and self.newest.snapshot == snapshot
                async with self.conn.transaction():
                    if await manifest.hold_source(self.conn, self.source_id):
                        # What was seen is kept only with the archive that follows from it: a job
                        # that fails before it is tried again, and must not count twice.
                        await self._record(seen)
                        begun = Seen(seen.unserved if same else 0, seen.waited)
                        await code_index_state.begin(self.conn, *key, len(held), begun)
                        await manifest.write(self.conn, *key, held)
                        draft.publish(f"{snapshot}.tar")
                self._warn(seen)
            elif held:
                await self._note(seen)
        if not held:
            await self._remove()

    def _seen(self) -> Seen:
        """What the spool and Zoekt show of the newest manifest. The spool was read before Zoekt, so
        a request still at work was seen as waiting."""
        waits = bool(self.pending)
        if self.newest is None or self.newest.snapshot in self.served:
            return Seen(0, waits)
        return Seen(self.newest.seen.unserved + (not waits), waits)

    async def _record(self, seen: Seen) -> None:
        """In the caller's transaction."""
        if self.newest is not None and seen != self.newest.seen:
            key = (self.source_id, self.key, self.newest.snapshot)
            await code_index_state.record(self.conn, *key, seen)

    def _warn(self, seen: Seen) -> None:
        if self.newest is None or seen.unserved <= self.newest.seen.unserved:
            return
        where = {"source_id": str(self.source_id), "repo_key": self.key}
        fields = {**where, "unserved": seen.unserved}
        logger.warning(
            "code index: an archive was taken and is not served", extra={"fields": fields}
        )

    async def _note(self, seen: Seen) -> None:
        """Keep what was seen when no archive is given; no request when it is known already."""
        if self.newest is not None and seen != self.newest.seen:
            async with self.conn.transaction():
                await self._record(seen)
        self._warn(seen)

    async def _leave_removal(self) -> None:
        """A request to remove the repository waits, and stays: it alone, without a manifest, so
        that the first job after the indexer has taken it finds a repository not yet indexed."""
        if self.pending != {"delete"}:
            await self._remove()
            return
        async with self.conn.transaction():
            if await manifest.hold_source(self.conn, self.source_id):
                await manifest.forget(self.conn, self.source_id, self.key)

    async def _remove(self) -> None:
        """Nothing of the repository is indexed: no manifest, no pending archive, no shard. What
        the indexer may be at work on (a request was seen) is asked to go, not only deleted."""
        with self.spool.draft(self.name) as draft:
            await draft.sync()
            async with self.conn.transaction():
                if await manifest.hold_source(self.conn, self.source_id):
                    await manifest.forget(self.conn, self.source_id, self.key)
                    if self.listed or self.pending:
                        draft.publish("delete")
                    else:
                        self.spool.clear(self.name)


async def index_code(
    env: Env, client: ZoektClient, source_id: UUID, *, force: bool = False
) -> None:
    """The code index job of one source. Without a Zoekt server or a spool it does nothing.
    With ``force`` every repository with files is archived again, whatever Zoekt serves, but for
    one that waits to be removed."""
    directory = env.settings.zoekt_spool_dir
    if directory is None or not client.configured:
        return
    async with env.connect() as conn:
        if await index_ledger.source_type(conn, source_id) != items.CONNECTOR_TYPE:
            return
        async with index_locks.code_lock(conn, source_id):
            spool = Spool(directory)
            pending = spool.pending(source_id)
            keys = pending.keys() | await manifest.repositories(conn, source_id)
            names = {key: query.repository_name(source_id, key) for key in keys}
            newest = await code_index_state.newest(conn, source_id)
            # Every answer of Zoekt is read before anything is spooled or removed.
            held = await client.shards(names.values())
            asked = {names[key]: newest[key].snapshot for key in newest.keys() & names.keys()}
            at_newest = await client.documents_at(asked)
            unknown = await client.unknown(source_id, set(names.values()))
            for key in sorted(keys | unknown):
                name = query.repository_name(source_id, key)
                shards = held.get(name)
                # A missing shard shows in the first count, a left-over one in the second.
                complete = (
                    key in newest
                    and shards is not None
                    and at_newest.get(name) == shards.documents == newest[key].files
                )
                versions = frozenset[str]() if shards is None else shards.versions
                listed = shards is not None or key in unknown
                repository = _Repository(
                    env,
                    conn,
                    spool,
                    source_id,
                    key,
                    newest.get(key),
                    versions,
                    complete,
                    listed,
                    pending.get(key, frozenset()),
                    force,
                )
                await repository.update()


def build_handler(env: Env, client: ZoektClient) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``code_index`` jobs."""

    async def handle(job: Job) -> None:
        await index_code(env, client, trigger_payload(job).source_id)

    return handle
