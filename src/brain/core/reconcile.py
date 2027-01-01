"""The ``reconcile`` handler: list everything, repair what events missed, refresh every item's
permissions (criterion 9; amendments M01-9 1, M02-8 11, M02-11 10).

Order of one run (a retried job reuses its ``sync_runs`` row, found by the job's idempotency key,
so the per-run change keys ``reconcile:<run>:<kind>`` replay as no-ops):

1. the snapshot of the source's live assets, of its last change, of the age of the evidence and of
   the items whose stored content is lost (``brain.core.catalog.lost_content``), in one
   ``REPEATABLE READ`` transaction (before ``discover``);
2. ``discover``; the collections are written in a transaction that holds the checkpoint lock;
3. the listed items, the oldest evidence first (``brain.core.reconcile_order_calc``), in slices of
   ``BRAIN_SYNC_BATCH_SIZE``: for each slice first the reads
   (``fetch`` with ``put`` for the items that need content, whose stored content is not confirmed
   (M12-22) or lost (M12-93), or whose revision is ``denied`` (M12-26); ``permissions()`` for every
   item, or ``permissions_of`` for several that need no content, ``docs/work/M12-72.md``; then the
   question whether the source still gives the content the read is to count for,
   ``docs/work/M12-100.md``), with no database connection held, then one write transaction that
   takes the source's ``sync_checkpoints`` lock first and writes each item
   (``brain.core.reconcile_write``);
4. the listed items the guard refused for their text (``docs/work/M02-15.md`` criterion 4 c), in
   write transactions of the same size: each counts as listed, is neither fetched nor read, and
   goes to the failure record with ``contract_violation`` and ``error`` evidence; one whose
   ``external_id`` was refused writes nothing and is counted ``refused``; a refused collection is
   not written, and the guard refuses every item that names it;
5. the items the source no longer lists (live in the snapshot), in write transactions of the same
   size. ``ItemGone`` from reconcile's own fetch is treated like a missing item;
6. the source's pass note (``brain.core.coverage``: ``Discovery.partial``), in a transaction that
   holds the checkpoint lock. The flag changes no other write.

A rate limit of the source (``RateLimited``, ``docs/work/M12-20.md`` decision 5) in ``fetch``,
``permissions()`` or ``permissions_of`` ends the reads, not the writes: the units already read are
written, then steps 4 and 5 as always (the listing is complete), and then the error is raised, so
there is no pass note and the run ends ``failed``. Of the listed items not reached, those a retired
collection holds or hides (asked once per slice from there on, ``docs/work/M05-21.md`` decision 5)
are still written as below; the others are not written, counted ``left_out``, and never missing. In
``discover`` it fails the run before anything is written.

The items read for this job already (**covered**, ``docs/work/M05-22.md`` decisions 2 and 3) come
last. A limit at one of them does not fail the run: every other item has been read. Those not read
again keep what they have and are counted ``kept``, and the run ends as one that met no limit,
unless the limit left a question open (``docs/work/M12-127.md``). How a limit beside the answers of
``permissions_of`` counts is ``brain.core.reconcile_read``'s.

The content store's refusal of a ``put`` (``docs/work/M12-95.md``) holds up nothing else: the item
keeps what it has, of its permissions only what they take away is written, and the next content is
tried, until three in a row or ten in all were refused. It is logged once, with the count and the
error's class. If one of these items waits for new content (``not_stored``), the covered items are
not read again, every write is made, and then the store's error is raised: no pass note, and the run
ends ``failed``. The last attempt of a job that ends so, or with a question open at a rate limit
(``docs/work/M12-127.md``), enqueues the jobs behind the run (``brain.core.engine_finish``).

Everything reconcile writes comes from the snapshot's comparison under the lock: an item a sync
changed since is left to that sync, counted ``skipped_concurrent`` and logged once per run with
the source id and the count only. A write that raises rolls its transaction back and the run fails
(status ``failed``, the error class in ``counts``); for an identified item whose deletion or
failure record raised, ``error`` evidence is written after the rollback on every attempt, so a
poison item is hidden at once.

A listed item of a retired collection (``brain.core.catalog.retired_reads``, M12-13) counts as
listed and is neither fetched nor read: the reader asks without a lock, only to save the calls, and
``write_unit`` decides under the lock. What a read made before the retirement takes away is written
(M12-96). They are counted ``retired``, and logged once per
run with the source id and the count only.

The connector's known-items view reads, per read, on a connection of its own in a short read-only
transaction, so no connection is held between reads (``brain.core.known_binding``).

Like the sync, it never touches its own ``jobs`` row (see ``brain.core.ingest``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence, Set
from dataclasses import replace
from datetime import datetime
from uuid import UUID

from brain.core import engine_finish, engine_source, known_binding
from brain.core.catalog import (
    checkpoints,
    evidence,
    histories,
    lost_content,
    runs,
    snapshot,
    sources,
)
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import Discovery, Source
from brain.core.engine_counts import Counts, log_refused
from brain.core.engine_env import Env, job_source
from brain.core.group_size_calc import GroupSize
from brain.core.item_writes import hide_item
from brain.core.job_types import Job, read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_end import pass_note
from brain.core.reconcile_order_calc import in_order, listed_names, unlisted
from brain.core.reconcile_read import Reader
from brain.core.reconcile_unit import refused_unit
from brain.core.reconcile_write import Unit, Writer, write_unit

logger = logging.getLogger(__name__)

_SNAPSHOT = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


def _slices[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[start : start + size] for start in range(0, len(items), size)]


def _with_lost(before: Mapping[str, AssetState], lost: Set[UUID]) -> dict[str, AssetState]:
    """``before``, with ``content_lost`` set for the items whose asset id is in ``lost``."""
    return {
        ext: replace(state, content_lost=True) if state.id in lost else state
        for ext, state in before.items()
    }


async def reconcile(env: Env, job: Job, *, after_run: tuple[str, ...] = ()) -> None:
    source_id = job_source(job)
    opened = await engine_source.for_job(env, source_id)  # before the run is opened
    if opened is None:
        return
    loaded, source = opened
    async with env.connect() as conn:
        run_id = await runs.start(
            conn,
            source_id,
            "reconcile",
            read_clock(env.clock),
            job_key=job.idempotency_key,
            job_attempt=job.attempts,
        )
    writer = Writer(env, source_id, run_id, job.attempts)
    totals = Counts()
    try:
        await _run(
            env,
            writer,
            totals,
            BoundConnector(
                engine_source.connector_for(loaded.row),
                known_binding.own_connection(env.connect),
            ),
            source,
            job.created_at,
        )
    except Exception as error:
        if writer.identified is not None:
            await hide_item(env.connect, env.clock, source_id, writer.identified)
        await engine_finish.fail(
            env,
            source_id,
            run_id,
            totals.with_error(error),
            engine_finish.kinds_after_failure(job, totals, after_run),
            job_attempt=job.attempts,
            meter=writer.meter,
        )
        raise
    if totals.get("skipped_concurrent"):
        logger.warning(
            "reconcile left items a sync changed",
            extra={
                "fields": {
                    "source_id": str(source_id),
                    "count": totals.get("skipped_concurrent"),
                }
            },
        )
    if totals.get("retired"):
        logger.info(
            "reconcile left items of retired collections",
            extra={"fields": {"source_id": str(source_id), "count": totals.get("retired")}},
        )
    await engine_finish.succeed(
        env,
        source_id,
        run_id,
        totals.as_dict(),
        after_run,
        job_attempt=job.attempts,
        meter=writer.meter,
    )


async def _run(
    env: Env,
    w: Writer,
    totals: Counts,
    connector: BoundConnector,
    source: Source,
    job_created_at: datetime,
) -> None:
    async with env.connect() as conn, conn.transaction():
        await conn.execute(_SNAPSHOT)
        w.seen_to, before = await snapshot.take(conn, w.source_id)
        read_before = await evidence.current_of_source(conn, w.source_id)
        lost = await lost_content.of_source(conn, w.source_id)
        stored = await histories.of_source(conn, w.source_id)  # before ``discover`` (M12-106)
    if lost:  # off the event loop, as the comparison below
        before = await asyncio.to_thread(_with_lost, before, lost)
    checked = await connector.discover(source)
    discovery = checked.discovery
    w.histories = {c.external_id: c.history for c in discovery.collections if c.history}
    await _collections(env, w, discovery, stored)
    size = env.settings.sync_batch_size
    # A long listing is ordered, and compared with the snapshot, off the event loop (M12-70): the
    # functions are pure and nothing else changes what they are given.
    order = await asyncio.to_thread(in_order, discovery.items, before, read_before, job_created_at)
    reader = Reader(env, w, totals, connector, source, before, read_before, order.covered_from)
    reader.group = GroupSize(w.job_attempt)
    for start in range(0, len(order.items), size):
        units = await reader.read(order.items[start : start + size], start)
        if units:
            await _write(env, w, totals, units)
    reader.refusals.log(w.source_id)
    refused = [entry for entry in checked.refused_items if entry.external_id is not None]
    if len(checked.refused_items) > len(refused):  # no id: nothing written, counted refused
        totals.add("refused", len(checked.refused_items) - len(refused))
    for found_refused in _slices(refused, size):
        await _write(env, w, totals, [refused_unit(env, before, entry) for entry in found_refused])
    if checked.refused_items or checked.refused_collections:
        log_refused(
            w.source_id,
            len(checked.refused_items) + len(checked.refused_collections),
            checked.refused_fields(),
        )
    names = await asyncio.to_thread(listed_names, order.items, refused)
    missing = await asyncio.to_thread(unlisted, before, names)
    for gone in _slices(missing, size):
        await _write(env, w, totals, [Unit(ext, before[ext], delete=True) for ext in gone])
    if (failure := reader.failure) is not None:  # after every write that needs no read
        raise failure
    await pass_note(env, w, checked.partial, stored | w.histories)


async def _collections(
    env: Env, w: Writer, discovery: Discovery, before: Mapping[str, str]
) -> None:
    if not discovery.collections:
        return
    async with env.connect() as conn, conn.transaction():
        await checkpoints.lock(conn, w.source_id, read_clock(env.clock))
        for collection in discovery.collections:
            stored = await sources.upsert_collection(
                conn, w.source_id, collection.external_id, collection.name
            )
            w.collections[collection.external_id] = stored.id
            if collection.history is not None:
                await histories.name_as_listed(
                    conn, stored.id, collection.history, before.get(collection.external_id)
                )


async def _write(env: Env, w: Writer, totals: Counts, units: Sequence[Unit]) -> None:
    w.counts = Counts()
    async with env.connect() as conn, conn.transaction():
        await checkpoints.lock(conn, w.source_id, read_clock(env.clock))
        for unit in units:
            await write_unit(w, conn, unit)
    totals.merge(w.counts)  # after the commit
    fetched = w.meter.pending
    async with env.connect() as conn:
        if await runs.set_counts(
            conn, w.run_id, totals.as_dict(), job_attempt=w.job_attempt, fetched_bytes=fetched
        ):
            w.meter.wrote(fetched)
