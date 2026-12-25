"""Rebuild the document index from the catalog, and check it (spec D6; ``docs/work/M08-9.md``).

A rebuild fills a new physical index from the catalog, the extraction records and the content
store, through the index job's own writer, and reads nothing from the old index. Every entry
names another index than the new one, so the ledger decides nothing about what is written. The
alias moves in one request, and only when the new index holds as many documents as the ledger
says. While it builds, the index lock is held exclusively and index jobs do nothing; the
**catch-up** then runs each source's job, and the old index is deleted after a grace period for
the searches in flight.

The locks end with the database session, and a request that is under way does not. So what is
deleted and what is switched is decided while the connection that holds them still answers, and
OpenSearch itself refuses the alias a second index (``docs/work/M12-76.md``).

The check writes nothing and loads no content. Reports and log events hold index names, counts,
source ids and error class names only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final
from uuid import UUID

from brain.core.embeddings import Embedder
from brain.core.engine_env import Env
from brain.search import index_job, index_locks
from brain.search import index_ledger as ledger
from brain.search import index_mapping_policy as mapping
from brain.search.index_writer import Writer
from brain.search.opensearch_client import OpenSearchClient
from brain.search.search_errors import (
    IndexRejected,
    IndexUnavailable,
    RebuildIncomplete,
    SearchError,
)

logger = logging.getLogger(__name__)

PAGE: Final = index_job.PAGE
OK: Final = "ok"
NO_INDEX: Final = "no_index"
STALE: Final = "stale"
PENDING: Final = "pending"
COUNT: Final = "count"


@dataclass(frozen=True)
class RebuildReport:
    index: str
    replaced: tuple[str, ...]
    sources: int
    items: int
    documents: int
    catch_up_failed: int = 0  # sources whose catch-up failed


@dataclass(frozen=True)
class CheckReport:
    state: str  # OK, NO_INDEX, STALE, PENDING or COUNT
    index: str | None = None
    documents: int = 0  # of the entries naming the index
    indexed: int = 0  # the index's own count
    pending: int = 0


@dataclass(frozen=True)
class _Built:
    report: RebuildReport
    switched_at: datetime


async def _prove_lock(conn: ledger.Conn) -> None:
    """One statement on the connection that holds the locks. They end with its session, and then
    this raises: what was read before it was read under them."""
    async with conn.transaction():
        await conn.execute("SELECT 1")


async def delete_unnamed(
    client: OpenSearchClient, conn: ledger.Conn, alias: str, live: list[str]
) -> int:
    """Delete the indexes of this alias other than ``live``, those it names: a failed rebuild, a
    removed alias. How many. The caller holds the rebuild lock on ``conn``, has read ``live`` under
    it and keeps index jobs from creating an index meanwhile.

    Nobody else took the lock before the statement, so no index on the list is one that another
    rebuild fills. But the switch of a rebuild that lost the lock can still arrive and make one of
    them live. So while the alias names an index, OpenSearch deletes only as long as it does:
    ``IndexRejected`` when it has moved on, and nothing is deleted. Without a live index there is
    none to keep: a rebuild goes on to build one."""
    listed = await client.alias_indexes(alias)
    unnamed = [n for n in listed if n not in live and mapping.is_owned_index(alias, n)]
    await _prove_lock(conn)
    for name in unnamed:
        if live:
            await client.delete_beside(name, alias, live)
        else:
            await client.delete_index(name)
    return len(unnamed)


async def _discard(client: OpenSearchClient, alias: str, new: str, asked: list[str] | None) -> None:
    """Delete the index of a failed rebuild, unless the alias names it. An index left behind is
    deleted by the next rebuild.

    ``asked`` is what the alias named when a switch was sent that got no answer. That one can still
    arrive: the index goes only while the alias is where it was, and stays if there was none."""
    try:
        if asked is None:
            if new not in await client.alias_targets(alias):
                await client.delete_index(new)
        elif asked:
            await client.delete_beside(new, alias, asked)
    except SearchError as error:
        fields = {"error_type": type(error).__name__, "step": "discard"}
        logger.error("index_rebuild_failed", extra={"fields": fields})


async def _build(
    env: Env,
    conn: ledger.Conn,
    embedder: Embedder | None,
    client: OpenSearchClient,
    new: str,
) -> int:
    """Fill ``new`` from the catalog and compare it with the ledger; the number of sources."""
    sources = await ledger.enabled_sources(conn)
    for source_id, connector_type in sources:
        writer = index_job.writer_for(env, conn, client, source_id, connector_type, new)
        await index_job.write_source(writer, embedder)
    await client.refresh(new)
    if await client.count(new) != (await ledger.totals(conn, new))[1]:
        raise RebuildIncomplete
    return len(sources)


async def _build_and_switch(
    env: Env, conn: ledger.Conn, embedder: Embedder | None, client: OpenSearchClient
) -> _Built:
    """Under the exclusive index lock: clean up, build, switch, and forget the other entries."""
    alias = env.settings.search_index
    old = await client.alias_targets(alias)
    await delete_unnamed(client, conn, alias, old)
    space = None if embedder is None else embedder.space
    new = index_job.new_generation(env, space)
    body = mapping.index_body(space, env.settings.search_index_replicas)
    await client.create_index(new, body, exists_ok=False)
    asked: list[str] | None = None
    try:
        sources = await _build(env, conn, embedder, client, new)
        # Again: an index job that lost the lock can have made a first index and alias meanwhile.
        named = await client.alias_targets(alias)
        await _prove_lock(conn)
        asked = named
        await client.switch_alias(new, alias, named)
        if await client.alias_targets(alias) != [new]:
            raise IndexRejected
    except Exception as error:
        unanswered = isinstance(error, IndexUnavailable)
        await _discard(client, alias, new, asked if unanswered else None)
        raise
    switched_at = env.clock()
    logger.info("index_rebuild_switched", extra={"fields": {"index": new, "replaced": old}})
    await ledger.forget_other_indexes(conn, new)
    items, documents = await ledger.totals(conn, new)
    return _Built(RebuildReport(new, tuple(old), sources, items, documents), switched_at)


def _catch_up_failure(error: Exception, source_id: UUID | None) -> None:
    fields = {"error_type": type(error).__name__, "source_id": source_id and str(source_id)}
    logger.warning("index_rebuild_catch_up_failed", extra={"fields": fields})


async def _catch_up(env: Env, embedder: Embedder | None, client: OpenSearchClient) -> int:
    """Run the index job of every enabled source; the number that failed. It repairs what changed
    while the index lock was held, including every job that was deferred."""
    try:
        async with env.connect() as conn:
            sources = await ledger.enabled_sources(conn)
    except Exception as error:
        _catch_up_failure(error, None)
        return 1
    failed = 0
    for source_id, _ in sources:
        try:
            await index_job.index_source(env, embedder, client, source_id)
        except Exception as error:
            _catch_up_failure(error, source_id)
            failed += 1
    return failed


async def rebuild(
    env: Env,
    embedder: Embedder | None,
    client: OpenSearchClient,
    *,
    lock_wait: float,
    grace: float,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> RebuildReport:
    """Replace the index behind the alias with one built from the catalog.

    ``RebuildBusy``: another rebuild or check runs; nothing was done. ``IndexBusy``: index jobs
    kept the index for ``lock_wait`` seconds. On any failure before the switch the alias and its
    index are left as they were. The replaced indexes are deleted ``grace`` seconds after the
    switch."""
    async with env.connect() as conn, index_locks.rebuild_lock(conn):
        logger.info("index_rebuild_started", extra={"fields": {}})
        try:
            async with index_locks.index_lock(conn, lock_wait):
                built = await _build_and_switch(env, conn, embedder, client)
        except Exception as error:
            fields = {"error_type": type(error).__name__}
            logger.error("index_rebuild_failed", extra={"fields": fields})
            await _catch_up(env, embedder, client)
            raise
        failed = await _catch_up(env, embedder, client)
        if built.report.replaced:
            if grace > 0:
                passed = (env.clock() - built.switched_at).total_seconds()
                await sleep(max(0.0, grace - passed))
            for name in built.report.replaced:
                if mapping.is_owned_index(env.settings.search_index, name):
                    await client.delete_index(name)
        report = replace(built.report, catch_up_failed=failed)
        logger.info("index_rebuild_finished", extra={"fields": vars(report)})
        return report


async def _pending_of(writer: Writer) -> set[UUID]:
    """The assets the next index job of the writer's source would do something about. One the
    terms leave out has no entry by design and stays pending for ever: that is not work."""
    conn, source_id = writer.conn, writer.source_id
    found: set[UUID] = set()
    after: UUID | None = None
    while page := await ledger.pending_page(
        conn, source_id, after, index=writer.index, layout=writer.layout, limit=PAGE
    ):
        found |= set(await writer.terms([pending.asset_id for pending in page]))
        after = page[-1].asset_id
    after = None
    while leaving := await ledger.leaving_page(conn, source_id, after, PAGE):
        found |= {entry.asset_id for entry in leaving}
        after = leaving[-1].asset_id
    after = None
    while entries := await ledger.entry_page(conn, source_id, after, PAGE):
        kept = await writer.terms([entry.asset_id for entry in entries])
        found |= {entry.asset_id for entry in entries if entry.asset_id not in kept}
        after = entries[-1].asset_id
    return found


async def check(env: Env, embedder: Embedder | None, client: OpenSearchClient) -> CheckReport:
    """Compare the index with the catalog, changing nothing; the first problem found."""
    alias = env.settings.search_index
    space = None if embedder is None else embedder.space
    async with env.connect() as conn, index_locks.rebuild_lock(conn):
        targets = await client.alias_targets(alias)
        if not targets:
            return CheckReport(NO_INDEX)
        if not await index_job.is_usable(client, alias, targets, space):
            return CheckReport(STALE)
        index = targets[0]
        pending: set[UUID] = set()
        for source_id, connector_type in await ledger.enabled_sources(conn):
            writer = index_job.writer_for(env, conn, client, source_id, connector_type, index)
            pending |= await _pending_of(writer)
        if pending:
            return CheckReport(PENDING, index, pending=len(pending))
        documents = (await ledger.totals(conn, index))[1]
        indexed = await client.count(index)
        state = OK if indexed == documents else COUNT
        return CheckReport(state, index, documents=documents, indexed=indexed)
