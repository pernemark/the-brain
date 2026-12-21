"""The ``reconcile`` handler: list everything, repair what events missed, refresh every item's
permissions (criterion 9; amendments M01-9 1, M02-8 11, M02-11 10).

Order of one run (a retried job reuses its ``sync_runs`` row, found by the job's idempotency key,
so the per-run change keys ``reconcile:<run>:<kind>`` replay as no-ops):

1. the snapshot of the source's assets, in one statement of its own short transaction (before
   ``discover``);
2. ``discover``; the collections are written in a transaction that holds the checkpoint lock;
3. the listed items, in slices of ``BRAIN_SYNC_BATCH_SIZE``: for each slice first the reads
   (``fetch`` with ``put`` for the items that need content, ``permissions()`` for every item),
   with no database connection held, then one write transaction that takes the source's
   ``sync_checkpoints`` lock first and writes each item (``brain.core.reconcile_write``);
4. the items the source no longer lists (live in the snapshot), in write transactions of the same
   size. ``ItemGone`` from reconcile's own fetch is treated like a missing item.

Everything reconcile writes comes from the snapshot's comparison under the lock: an item a sync
changed since is left to that sync, counted ``skipped_concurrent`` and logged once per run with
the source id and the count only. A write that raises rolls its transaction back and the run fails
(status ``failed``, the error class in ``counts``); for an identified item whose deletion or
failure record raised, ``error`` evidence is written after the rollback on every attempt, so a
poison item is hidden at once.

Like the sync, it never touches its own ``jobs`` row (see ``brain.core.ingest``).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from uuid import UUID

from brain.core import engine_source
from brain.core.catalog import checkpoints, runs, snapshot, sources
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import CheckedConnector, Discovery, Source
from brain.core.connector_values import DiscoveredItem
from brain.core.engine_counts import Counts, class_name
from brain.core.engine_env import Env, job_source
from brain.core.item_reads import GONE, fetch_item, read_permissions
from brain.core.item_writes import hide_item
from brain.core.job_types import Job, read_clock
from brain.core.reconcile_calc import needs_ingest
from brain.core.reconcile_write import Unit, Writer, write_unit

logger = logging.getLogger(__name__)


def _slices[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[start : start + size] for start in range(0, len(items), size)]


async def reconcile(env: Env, job: Job) -> None:
    source_id = job_source(job)
    row = await engine_source.load_source(env, source_id)
    if row is None:
        return
    async with env.connect() as conn:
        run_id = await runs.start(
            conn, source_id, "reconcile", read_clock(env.clock), job_key=job.idempotency_key
        )
    writer = Writer(env, source_id, run_id)
    totals = Counts()
    try:
        await _run(
            env,
            writer,
            totals,
            engine_source.connector_for(row),
            engine_source.source_for(row, env.settings),
        )
    except Exception as error:
        if writer.identified is not None:
            await hide_item(env.connect, env.clock, source_id, writer.identified)
        await _finish(env, run_id, "failed", totals.with_error(error))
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
    await _finish(env, run_id, "succeeded", totals.as_dict())


async def _run(
    env: Env, w: Writer, totals: Counts, connector: CheckedConnector, source: Source
) -> None:
    async with env.connect() as conn, conn.transaction():
        before = await snapshot.source_state(conn, w.source_id)
    discovery = await connector.discover(source)
    await _collections(env, w, discovery)
    size = env.settings.sync_batch_size
    listed = list(discovery.items)
    for found in _slices(listed, size):
        units = [await _unit(env, w, connector, source, before, item) for item in found]
        await _write(env, w, totals, units)
    names = {item.ref.external_id for item in listed}
    missing = sorted(ext for ext, state in before.items() if state.live and ext not in names)
    for gone in _slices(missing, size):
        await _write(env, w, totals, [Unit(ext, before[ext], delete=True) for ext in gone])


async def _collections(env: Env, w: Writer, discovery: Discovery) -> None:
    if not discovery.collections:
        return
    async with env.connect() as conn, conn.transaction():
        await checkpoints.lock(conn, w.source_id, read_clock(env.clock))
        for collection in discovery.collections:
            stored = await sources.upsert_collection(
                conn, w.source_id, collection.external_id, collection.name
            )
            w.collections[collection.external_id] = stored.id


async def _unit(
    env: Env,
    w: Writer,
    connector: CheckedConnector,
    source: Source,
    before: dict[str, AssetState],
    item: DiscoveredItem,
) -> Unit:
    ext = item.ref.external_id
    old = before.get(ext)
    ingest = needs_ingest(old, item)
    fetch = None
    if ingest and item.status == "available":
        fetch = await fetch_item(connector, source, item.ref, env.store)
        if fetch.status == GONE:  # treated like a missing item (no read, no evidence)
            return Unit(ext, old, item, fetch, delete=True)
    read = await read_permissions(connector, source, item.ref, env.clock)
    return Unit(ext, old, item, fetch, read, ingest)


async def _write(env: Env, w: Writer, totals: Counts, units: Sequence[Unit]) -> None:
    w.counts = Counts()
    async with env.connect() as conn, conn.transaction():
        await checkpoints.lock(conn, w.source_id, read_clock(env.clock))
        for unit in units:
            await write_unit(w, conn, unit)
    totals.merge(w.counts)  # after the commit
    async with env.connect() as conn:
        await runs.set_counts(conn, w.run_id, totals.as_dict())


async def _finish(env: Env, run_id: UUID, status: str, counts: dict[str, int | str]) -> None:
    try:
        async with env.connect() as conn:
            await runs.finish(conn, run_id, status, counts, read_clock(env.clock))
    except Exception as error:  # the run row is a record: keep the original failure
        if status == "succeeded":
            raise
        logger.warning("run not finished", extra={"fields": {"error_class": class_name(error)}})
