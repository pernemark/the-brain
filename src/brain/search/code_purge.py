"""The code index's part of the purge (``docs/work/M12-6.md`` decision 7).

It runs after the catalog part, whose cascade took the purged files out of their manifests. A
repository is **stale** when Zoekt serves, or the spool holds, a snapshot without a manifest or
with one that lost a file. All is read and written under the source's code lock: the code index job
reads the catalog and spools under it, so none spools from a catalog read before the purge.

An enabled source with a stale repository gets one run of the code index job's own function, after
that lock is released. For a disabled source every stale repository is asked to be removed, and the
job builds it again once the source is enabled. A removed source loses all it has.

Nothing here decides access or reads a file's content.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import UUID

from brain.core.engine_env import Env
from brain.search import code_items_policy as items
from brain.search import code_manifest as manifest
from brain.search import index_locks
from brain.search import zoekt_query_policy as query
from brain.search.code_index_job import index_code
from brain.search.code_spool import Spool
from brain.search.search_errors import SpoolFailed
from brain.search.zoekt_client import ZoektClient

_ARCHIVE: Final = re.compile(rf"({query.NAME.pattern})\.(?P<snapshot>{query.SNAPSHOT})\.tar")
_WHOLE = (
    "SELECT s.repo_key, s.snapshot FROM code_index_snapshots s WHERE s.source_id = %s "
    "AND s.files = (SELECT count(*) FROM code_index_files f WHERE f.source_id = s.source_id "
    "AND f.repo_key = s.repo_key AND f.snapshot = s.snapshot)"
)


@dataclass(frozen=True, slots=True)
class CodePurge:
    """``repositories`` were stale, or the removed source's. ``waiting`` of them are still served,
    until the indexer has worked and Zoekt has seen it."""

    repositories: int = 0
    waiting: int = 0


def _spooled(directory: Path, source_id: UUID) -> set[tuple[str, str]]:
    """``(repository, snapshot)`` of every pending archive of the source."""
    try:
        names = os.listdir(directory)
    except OSError:
        raise SpoolFailed from None
    found: set[tuple[str, str]] = set()
    for name in names:
        archive = _ARCHIVE.fullmatch(name)
        parsed = None if archive is None else query.parse_name(archive[1])
        if archive is not None and parsed is not None and parsed[0] == source_id:
            found.add((parsed[1], archive["snapshot"]))
    return found


async def _remove(conn: manifest.Conn, spool: Spool, source_id: UUID, key: str) -> None:
    """No manifest, no pending archive, and a request to remove every shard, listed or not: the
    indexer may be at work on an archive."""
    with spool.draft(query.repository_name(source_id, key)) as draft:
        await draft.sync()
        async with conn.transaction():
            await manifest.forget(conn, source_id, key)
            draft.publish("delete")


async def purge_code(
    env: Env,
    client: ZoektClient,
    source_id: UUID,
    connector_type: str,
    *,
    enabled: bool,
    removed: bool,
) -> CodePurge:
    """The code index step of one source. Without a Zoekt server or a spool it does nothing."""
    directory = env.settings.zoekt_spool_dir
    if directory is None or not client.configured or connector_type != items.CONNECTOR_TYPE:
        return CodePurge()
    async with env.connect() as conn, index_locks.code_lock(conn, source_id):
        spool = Spool(directory)
        # The spool before Zoekt: an archive the indexer takes meanwhile is seen in one of them.
        keys = spool.pending(source_id)
        there = _spooled(directory, source_id)
        keys |= await manifest.repositories(conn, source_id)
        names = {query.repository_name(source_id, key): key for key in keys}
        served = {names[name]: held for name, held in (await client.served(names)).items()}
        unknown = await client.unknown(source_id, set(names))
        async with conn.transaction():
            rows = await (await conn.execute(_WHOLE, (source_id,))).fetchall()
        whole = {(str(key), str(snapshot)) for key, snapshot in rows}
        there |= {(key, snapshot) for key, snapshots in served.items() for snapshot in snapshots}
        stale = keys | unknown if removed else unknown | {key for key, _ in there - whole}
        found = CodePurge(len(stale), len(stale & (served.keys() | unknown)))
        if not enabled:
            for key in sorted(stale):
                await _remove(conn, spool, source_id, key)
            return found
    if stale:
        await index_code(env, client, source_id)
    return found
