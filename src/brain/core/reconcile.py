"""The ``reconcile`` handler: list everything, repair what events missed, refresh every item's
permissions (criterion 9; amendments M01-9 1, M02-8 11, M02-11 10).

Order of one run (a retried job reuses its ``sync_runs`` row, found by the job's idempotency key,
so the per-run change keys ``reconcile:<run>:<kind>`` replay as no-ops):

1. the snapshot of the source's assets, in one statement of its own short transaction (before
   ``discover``);
2. ``discover``; the collections are written in a transaction that holds the checkpoint lock;
3. the listed items, in slices of ``BRAIN_SYNC_BATCH_SIZE``: for each slice first the reads
   (``fetch`` with ``put`` for the items that need content, whose stored content is not confirmed
   (M12-22) or whose revision is ``denied`` (M12-26), ``permissions()`` for every item),
   with no database connection held, then one write transaction that takes the source's
   ``sync_checkpoints`` lock first and writes each item (``brain.core.reconcile_write``);
4. the listed items the guard refused for their text (``docs/work/M02-15.md`` criterion 4 c), in
   write transactions of the same size: each counts as listed, is neither fetched nor read, and
   goes to the failure record with ``contract_violation`` and ``error`` evidence; one whose
   ``external_id`` was refused writes nothing and is counted ``refused``; a refused collection is
   not written, and the guard refuses every item that names it;
5. the items the source no longer lists (live in the snapshot), in write transactions of the same
   size. ``ItemGone`` from reconcile's own fetch is treated like a missing item;
6. the source's pass note (``brain.core.coverage``: ``Discovery.partial``), in a transaction that
   holds the checkpoint lock. The flag changes no other write.

A rate limit of the source (``RateLimited``, ``docs/work/M12-20.md`` decision 5) in ``fetch`` or
``permissions()`` ends the reads, not the writes: the units already read are written, then steps 4
and 5 as always (the listing is complete), and then the error is raised, so there is no pass note
and the run ends ``failed``. Of the listed items not reached, those a retired collection holds or
hides (asked once per slice from there on, ``docs/work/M05-21.md`` decision 5) are still written as
below; the others are not written, counted ``left_out``, and never
missing. In ``discover`` it fails the run before anything is written.

Everything reconcile writes comes from the snapshot's comparison under the lock: an item a sync
changed since is left to that sync, counted ``skipped_concurrent`` and logged once per run with
the source id and the count only. A write that raises rolls its transaction back and the run fails
(status ``failed``, the error class in ``counts``); for an identified item whose deletion or
failure record raised, ``error`` evidence is written after the rollback on every attempt, so a
poison item is hidden at once.

A listed item of a retired collection (``brain.core.catalog.retired_reads``, M12-13) counts as
listed and is neither fetched, read nor written: ``_held`` asks without a lock, only to save the
fetch, and ``write_unit`` decides under the lock. They are counted ``retired``, and logged once per
run with the source id and the count only.

The connector's known-items view reads, per read, on a connection of its own in a short read-only
transaction, so no connection is held between reads (``brain.core.known_binding``).

Like the sync, it never touches its own ``jobs`` row (see ``brain.core.ingest``).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from brain.core import coverage, engine_finish, engine_source, known_binding
from brain.core.catalog import checkpoints, retired_reads, runs, snapshot, sources
from brain.core.catalog.snapshot import AssetState
from brain.core.connector_api import Discovery, RateLimited, Source
from brain.core.connector_refusals import RefusedItem
from brain.core.connector_values import DiscoveredItem
from brain.core.engine_counts import Counts, log_refused
from brain.core.engine_env import Env, job_source
from brain.core.item_reads import (
    ERROR,
    GONE,
    FetchMeter,
    Read,
    fetch_item,
    read_permissions,
)
from brain.core.item_writes import hide_item
from brain.core.job_types import Job, read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_calc import needs_ingest, unconfirmed
from brain.core.reconcile_write import Unit, Writer, write_unit

logger = logging.getLogger(__name__)


def _slices[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[start : start + size] for start in range(0, len(items), size)]


async def reconcile(env: Env, job: Job, *, after_run: tuple[str, ...] = ()) -> None:
    source_id = job_source(job)
    loaded = await engine_source.load_source(env, source_id)
    if loaded is None:
        return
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
            engine_source.source_for(loaded, env.settings),
        )
    except Exception as error:
        if writer.identified is not None:
            await hide_item(env.connect, env.clock, source_id, writer.identified)
        await engine_finish.fail(
            env, run_id, totals.with_error(error), job_attempt=job.attempts, meter=writer.meter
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
    env: Env, w: Writer, totals: Counts, connector: BoundConnector, source: Source
) -> None:
    async with env.connect() as conn, conn.transaction():
        before = await snapshot.source_state(conn, w.source_id)
    checked = await connector.discover(source)
    discovery = checked.discovery
    await _collections(env, w, discovery)
    size = env.settings.sync_batch_size
    listed = list(discovery.items)
    limit: RateLimited | None = None
    for found in _slices(listed, size):
        units: list[Unit] = []
        for index, item in enumerate(found):
            if limit is not None:  # nothing is read any more
                units += await _not_reached(env, w, totals, before, found[index:])
                break
            unit = await _held(env, w, before, item)
            try:
                unit = unit or await _unit(env, connector, source, before, item, w.meter)
            except RateLimited as error:
                limit = error
                totals.add("left_out")
            else:
                units.append(unit)
        if units:
            await _write(env, w, totals, units)
    refused = [entry for entry in checked.refused_items if entry.external_id is not None]
    if len(checked.refused_items) > len(refused):  # no id: nothing written, counted refused
        totals.add("refused", len(checked.refused_items) - len(refused))
    for found_refused in _slices(refused, size):
        await _write(env, w, totals, [_refused_unit(env, before, entry) for entry in found_refused])
    if checked.refused_items or checked.refused_collections:
        log_refused(
            w.source_id,
            len(checked.refused_items) + len(checked.refused_collections),
            checked.refused_fields(),
        )
    names = {item.ref.external_id for item in listed}
    names.update(entry.external_id for entry in refused if entry.external_id is not None)
    missing = sorted(ext for ext, state in before.items() if state.live and ext not in names)
    for gone in _slices(missing, size):
        await _write(env, w, totals, [Unit(ext, before[ext], delete=True) for ext in gone])
    if limit is not None:  # after every write that needs no read
        raise limit
    await _pass_note(env, w, checked.partial)


async def _pass_note(env: Env, w: Writer, partial: bool) -> None:
    """The source's pass note, after the last write: a run that failed before writes none."""
    async with env.connect() as conn, conn.transaction():
        now = read_clock(env.clock)
        await checkpoints.lock(conn, w.source_id, now)
        await coverage.finish_pass(conn, w.source_id, partial, now)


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


async def _held(
    env: Env, w: Writer, before: dict[str, AssetState], item: DiscoveredItem
) -> Unit | None:
    """The unit of an item a retired collection holds or hides, which is not read; else None."""
    ext = item.ref.external_id
    async with env.connect() as conn:
        hold = await retired_reads.hold_of(conn, w.source_id, ext, item.collection_id, lock=False)
    return None if hold is None else Unit(ext, before.get(ext), item, held=True)


async def _not_reached(
    env: Env,
    w: Writer,
    totals: Counts,
    before: dict[str, AssetState],
    items: Sequence[DiscoveredItem],
) -> list[Unit]:
    """What ``_held`` gives for each of ``items``, asked once for all; the others are left out."""
    named = [(item.ref.external_id, item.collection_id) for item in items]
    async with env.connect() as conn:
        holds = await retired_reads.holds_of(conn, w.source_id, named)
    units = [
        Unit(item.ref.external_id, before.get(item.ref.external_id), item, held=True)
        for item, hold in zip(items, holds, strict=True)
        if hold is not None
    ]
    if len(units) < len(items):
        totals.add("left_out", len(items) - len(units))
    return units


async def _unit(
    env: Env,
    connector: BoundConnector,
    source: Source,
    before: dict[str, AssetState],
    item: DiscoveredItem,
    meter: FetchMeter,
) -> Unit:
    ext = item.ref.external_id
    old = before.get(ext)
    ingest, recheck = needs_ingest(old, item), unconfirmed(old, item)
    fetch = None
    if recheck or (ingest and item.status == "available"):
        fetch = await fetch_item(connector, source, item.ref, env.store, meter)
        if fetch.status == GONE:  # treated like a missing item (no read, no evidence)
            return Unit(ext, old, item, fetch, delete=True)
    read = await read_permissions(connector, source, item.ref, env.clock)
    return Unit(ext, old, item, fetch, read, ingest, recheck)


def _refused_unit(env: Env, before: dict[str, AssetState], entry: RefusedItem) -> Unit:
    """A listed item the guard refused: listed (never a missing-item deletion), neither fetched nor
    read; its read is ``error``, so an older grant never stays current."""
    assert entry.external_id is not None
    ext = entry.external_id
    return Unit(ext, before.get(ext), read=Read(ERROR, read_clock(env.clock)), refused=entry)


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
