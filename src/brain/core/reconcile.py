"""The ``reconcile`` handler: list everything, repair what events missed, refresh every item's
permissions (criterion 9; amendments M01-9 1, M02-8 11, M02-11 10).

Order of one run (a retried job reuses its ``sync_runs`` row, found by the job's idempotency key,
so the per-run change keys ``reconcile:<run>:<kind>`` replay as no-ops):

1. the snapshot of the source's assets and of the age of their evidence, in one ``REPEATABLE READ``
   transaction (before ``discover``);
2. ``discover``; the collections are written in a transaction that holds the checkpoint lock;
3. the listed items, the oldest evidence first (``brain.core.reconcile_order_calc``), in slices of
   ``BRAIN_SYNC_BATCH_SIZE``: for each slice first the reads
   (``fetch`` with ``put`` for the items that need content, whose stored content is not confirmed
   (M12-22) or whose revision is ``denied`` (M12-26), ``permissions()`` for every item), with no
   database connection held, then one write transaction that takes the source's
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

The items read for this job already (**covered**, ``docs/work/M05-22.md`` decisions 2 and 3) come
last. A limit at one of them does not fail the run: every other item has been read. Those not read
again keep what they have and are counted ``kept``, and the run ends as one that met no limit.

Everything reconcile writes comes from the snapshot's comparison under the lock: an item a sync
changed since is left to that sync, counted ``skipped_concurrent`` and logged once per run with
the source id and the count only. A write that raises rolls its transaction back and the run fails
(status ``failed``, the error class in ``counts``); for an identified item whose deletion or
failure record raised, ``error`` evidence is written after the rollback on every attempt, so a
poison item is hidden at once.

A listed item of a retired collection (``brain.core.catalog.retired_reads``, M12-13) counts as
listed and is neither fetched, read nor written: ``held`` asks without a lock, only to save the
fetch, and ``write_unit`` decides under the lock. They are counted ``retired``, and logged once per
run with the source id and the count only.

The connector's known-items view reads, per read, on a connection of its own in a short read-only
transaction, so no connection is held between reads (``brain.core.known_binding``).

Like the sync, it never touches its own ``jobs`` row (see ``brain.core.ingest``).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from brain.core import coverage, engine_finish, engine_source, known_binding
from brain.core.catalog import checkpoints, evidence, runs, snapshot, sources
from brain.core.connector_api import Discovery, RateLimited, Source
from brain.core.engine_counts import Counts, log_refused
from brain.core.engine_env import Env, job_source
from brain.core.item_writes import hide_item
from brain.core.job_types import Job, read_clock
from brain.core.known_binding import BoundConnector
from brain.core.reconcile_order_calc import in_order
from brain.core.reconcile_read import held, not_reached, read_unit, refused_unit
from brain.core.reconcile_write import Unit, Writer, write_unit

logger = logging.getLogger(__name__)

_SNAPSHOT = b"SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"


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
            job.created_at,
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
    env: Env,
    w: Writer,
    totals: Counts,
    connector: BoundConnector,
    source: Source,
    job_created_at: datetime,
) -> None:
    async with env.connect() as conn, conn.transaction():
        await conn.execute(_SNAPSHOT)
        before = await snapshot.source_state(conn, w.source_id)
        read_before = await evidence.current_of_source(conn, w.source_id)
    checked = await connector.discover(source)
    discovery = checked.discovery
    await _collections(env, w, discovery)
    size = env.settings.sync_batch_size
    order = in_order(discovery.items, before, read_before, job_created_at)
    limit: RateLimited | None = None
    unread = "left_out"
    for start in range(0, len(order.items), size):
        found = order.items[start : start + size]
        units: list[Unit] = []
        for index, item in enumerate(found):
            if limit is not None:  # nothing is read any more
                units += await not_reached(env, w, totals, before, found[index:], unread)
                break
            unit = await held(env, w, before, item)
            try:
                unit = unit or await read_unit(env, connector, source, before, item, w.meter)
            except RateLimited as error:
                limit = error
                if start + index >= order.covered_from:
                    unread = "kept"
                totals.add(unread)
            else:
                units.append(unit)
        if units:
            await _write(env, w, totals, units)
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
    names = {item.ref.external_id for item in order.items}
    names.update(entry.external_id for entry in refused if entry.external_id is not None)
    missing = sorted(ext for ext, state in before.items() if state.live and ext not in names)
    for gone in _slices(missing, size):
        await _write(env, w, totals, [Unit(ext, before[ext], delete=True) for ext in gone])
    if limit is not None and unread != "kept":  # after every write that needs no read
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
