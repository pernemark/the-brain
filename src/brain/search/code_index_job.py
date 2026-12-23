"""The ``code_index`` pipeline job: Zoekt holds each repository's current files (M08-5).

Level-triggered and idempotent (``brain.core.job_registry``): for every repository of the source it
compares the snapshot of the catalog's current files with the newest manifest and with what Zoekt
serves, and when they differ it writes a new archive to the indexer's spool. A shard that is older
than the catalog, whatever the reason, is replaced by the next run. Until then its files map to
revisions that are no longer current, which ``verify_hits`` drops.

The manifest is written before its archive reaches the spool, and both while the source's row is
held against a purge (M12-6). This module decides nothing about access: the index holds the files
of every live asset, whoever may see it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

from brain.core.engine_env import Env
from brain.core.git_mirror import open_for_read
from brain.core.job_registry import AFTER_RUN
from brain.core.job_types import Job
from brain.core.pipeline_trigger import trigger_payload
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search import index_ledger, index_locks
from brain.search import zoekt_query_policy as query
from brain.search.code_archive import write_archive
from brain.search.code_items_policy import CodeFile
from brain.search.code_spool import Spool
from brain.search.zoekt_client import ZoektClient

JOB_KIND = "code_index"
JOB_AFTER = AFTER_RUN


@dataclass(frozen=True, repr=False)
class _Repository:
    """One repository of a job. ``served`` is the snapshots Zoekt has of it."""

    env: Env
    conn: manifest.Conn
    spool: Spool
    source_id: UUID
    key: str
    served: frozenset[str]
    listed: bool
    force: bool  # archive again, even what Zoekt already serves (a reindex)

    @property
    def name(self) -> str:
        return query.repository_name(self.source_id, self.key)

    async def is_done(self, files: list[CodeFile]) -> bool:
        """Whether ``files`` are what Zoekt serves and the newest manifest describes."""
        snapshot = items.snapshot_id(files)
        if self.served != {snapshot}:
            return False
        return await manifest.is_newest(self.conn, self.source_id, self.key, snapshot, files)

    async def update(self) -> None:
        files = await manifest.live_files(self.conn, self.source_id, self.key)
        settings = self.env.settings
        max_bytes = min(items.MAX_INDEXED_FILE_BYTES, settings.max_item_bytes)
        mirror = await open_for_read(settings, self.source_id, self.key) if files else None
        plan = items.planned(files, max_bytes)
        if mirror is None or plan == []:
            await self._remove()
            return
        # The archive of an unchanged repository is not made: that would read every blob.
        if plan is not None and not self.force and await self.is_done(plan):
            return
        with self.spool.draft(self.name) as draft:
            held = await write_archive(mirror, files, draft.file, max_bytes)
            if held and (self.force or not await self.is_done(held)):
                await draft.sync()
                snapshot = items.snapshot_id(held)
                async with self.conn.transaction():
                    if await manifest.hold_source(self.conn, self.source_id):
                        await manifest.write(self.conn, self.source_id, self.key, snapshot, held)
                        draft.publish(f"{snapshot}.tar")
        if not held:
            await self._remove()

    async def _remove(self) -> None:
        """Nothing of the repository is indexed: no manifest, no pending archive, no shard."""
        with self.spool.draft(self.name) as draft:
            await draft.sync()
            async with self.conn.transaction():
                if await manifest.hold_source(self.conn, self.source_id):
                    await manifest.forget(self.conn, self.source_id, self.key)
                    if self.listed:
                        draft.publish("delete")
                    else:
                        self.spool.clear(self.name)


async def index_code(
    env: Env, client: ZoektClient, source_id: UUID, *, force: bool = False
) -> None:
    """The code index job of one source. Without a Zoekt server or a spool it does nothing.
    With ``force`` every repository with files is archived again, whatever Zoekt serves."""
    directory = env.settings.zoekt_spool_dir
    if directory is None or not client.configured:
        return
    async with env.connect() as conn:
        if await index_ledger.source_type(conn, source_id) != items.CONNECTOR_TYPE:
            return
        async with index_locks.code_lock(conn, source_id):
            spool = Spool(directory)
            keys = spool.pending(source_id) | await manifest.repositories(conn, source_id)
            served = await client.snapshots(source_id)
            for key in sorted(keys | set(served)):
                versions = served.get(key, frozenset())
                repository = _Repository(
                    env, conn, spool, source_id, key, versions, listed=key in served, force=force
                )
                await repository.update()


def build_handler(env: Env, client: ZoektClient) -> Callable[[Job], Awaitable[None]]:
    """The handler of ``code_index`` jobs."""

    async def handle(job: Job) -> None:
        await index_code(env, client, trigger_payload(job).source_id)

    return handle
