"""The ``sync`` handler: changes since the checkpoint, fetched, stored, catalogued and evidenced.

One transaction per ``ChangeBatch`` (criterion 4, amendments M02-11 2): it locks the source's
``sync_checkpoints`` row (insert if missing, then ``FOR UPDATE``) **before** it reads the
checkpoint, so two syncs, and a sync and a reconcile, of one source run batch by batch, one after
the other. The checkpoint it reads is the last committed one (a NULL checkpoint is "none": a
backfill). It calls ``changes``, handles every change in its own savepoint
(``brain.core.ingest_item``) and saves ``next_checkpoint`` in the same transaction, so the
checkpoint is never committed without the items it covers, and a crash before the commit leaves
neither. An entry the guard refused for its text is handled in its place in the batch
(``ingest_item.handle_refused``) and never fails the batch; one log line per batch names the
refused fields and their count, never a value or an external id. A refused checkpoint refuses
the whole batch: nothing of it is written. The transaction runs at READ COMMITTED and has no
``lock_timeout``. A batch with more entries than ``BRAIN_SYNC_BATCH_SIZE`` fails the run closed
with nothing committed.

A batch **stands still** when it says "more" and its next checkpoint is the one it started from,
with entries or without (``docs/work/M12-17.md`` decisions 1 to 3). The second in a row of one run
ends it with ``NoProgress``, raised after that batch committed: what was read is applied. One is
allowed, since a connector may have done work the checkpoint does not show. A batch that moves the
checkpoint, or completes the pass, starts the count again.

A **read of the permissions counts for a content only if the source still gave it after the read**
(``docs/work/M12-100.md``), and a read that does not say ``at_one_moment`` is made twice before it
(``docs/work/M12-104.md``). An entry with fetched content waits for that question
(``brain.core.ingest_item.flush``), at the latest until the batch ends. How many wait follows from
the attempt of the job (``brain.core.group_size_calc``).

A **rate limit** of the source (``RateLimited``, ``docs/work/M12-20.md`` decision 4) in ``fetch`` or
``permissions()`` ends the reads of the batch, not the batch: what was read, and what needs no
read, is committed (``brain.core.ingest_item``), without the checkpoint, the partial flag or the
pass note, and only then is the error raised. The run ends ``failed`` with ``RateLimited``, never
with ``NoProgress``. The next attempt reads the same checkpoint and finds the logged keys, so
attempts advance through the batch. In ``changes`` it fails the run as any error does: nothing is
written.

A **content store that refuses** a ``put`` (``docs/work/M12-95.md`` decision 5) ends the run in the
same way, with the store's error, and unlike a limit it does not end the reads: the entries behind
the refused one are fetched, until three in a row or ten in all were refused. Nothing of an entry
whose content was not stored is written but what the item's permissions take away now; an item with
an entry applied before it in the batch is hidden. A run stands at such a batch until the store
takes the content; the reconcile brings what comes behind it. When a limit was met as well, the
limit is raised.

A partial batch (``ChangeBatch.partial``) is remembered with the checkpoint until the pass ends;
the batch that completes the pass writes the source's pass note (``brain.core.coverage``) in the
same transaction, so a pass resumed by a later attempt keeps the flag of the batches committed
before it.

The run row (``sync_runs``) is written in its own short transactions with the batch connection
released: started before the first batch, its counts after each commit, finished at the end. A
batch that rolls back still leaves a finished run with status ``failed`` and the error class. Each
of these writes adds the bytes fetched since the last one, rolled back batches included (M12-21).
After the rollback of a failing deletion or failure record for an identified item, ``error``
evidence is written for that item (every attempt), then the original exception is raised again for
the worker to retry (M02-4). Cancellation is never caught. A run that ends ``succeeded`` enqueues
its pipeline triggers in the same transaction (``brain.core.engine_finish``); one that ends
``failed`` enqueues none, but for the last attempt that leaves an item without its new content.

Heartbeat rule (M02-11 1): this handler never reads, locks or updates its own ``jobs`` row (no
``heartbeat``, ``complete``, ``fail`` or ``SELECT ... FOR UPDATE`` on ``jobs``), on its batch
connection or any other, so the worker's heartbeat, which takes a pool connection for one
statement, only ever waits for a connection and never for a lock this handler holds. A handler
holds at most two pool connections at once (the batch and the content store's ledger write). The
connector's known-items view reads on the batch connection, in a savepoint, only during a connector
call (``brain.core.known_binding``)."""

from __future__ import annotations

import logging
from uuid import UUID

from brain.core import coverage, engine_finish, engine_source, history_reconcile, known_binding
from brain.core.catalog import checkpoints, histories, runs
from brain.core.connector_api import Change, Checkpoint
from brain.core.connector_refusals import RefusedChange
from brain.core.engine_counts import Counts, log_refused
from brain.core.engine_env import Env, job_source
from brain.core.engine_errors import BatchTooLarge, NoProgress
from brain.core.group_size_calc import GroupSize
from brain.core.ingest_item import flush, handle, handle_refused
from brain.core.ingest_writes import Context
from brain.core.item_reads import FetchMeter
from brain.core.item_writes import hide_item
from brain.core.job_types import Job, read_clock

logger = logging.getLogger(__name__)


async def sync(env: Env, job: Job, *, after_run: tuple[str, ...] = ()) -> None:
    source_id = job_source(job)
    opened = await engine_source.for_job(env, source_id)  # before the run is opened
    if opened is None:
        return
    loaded, source = opened
    async with env.connect() as conn:
        kind = "incremental" if await checkpoints.peek(conn, source_id) else "backfill"
        run_id = await runs.start(
            conn,
            source_id,
            kind,
            read_clock(env.clock),
            job_key=job.idempotency_key,
            job_attempt=job.attempts,
        )
    totals = Counts()
    ctx = Context(
        source_id,
        engine_source.connector_for(loaded.row),
        source,
        env.store,
        env.clock,
        Counts(),
        group=GroupSize(job.attempts),
    )
    try:
        standstills = 0  # consecutive batches of this run that stood still
        while True:
            ctx.next_batch()
            more, stood_still = await _batch(env, ctx)
            totals.merge(ctx.counts)  # after the commit
            await _record(env, run_id, totals, job.attempts, ctx.meter)
            ctx.refusals.log(source_id)
            if (failure := ctx.failure) is not None:  # after the commit: what was read is kept
                raise failure
            if not more:
                break
            standstills = standstills + 1 if stood_still else 0
            if standstills == 2:  # outside the batch transaction: nothing is rolled back
                raise NoProgress()
    except Exception as error:
        if ctx.identified is not None:
            await hide_item(env.connect, env.clock, source_id, ctx.identified)
        await engine_finish.fail(
            env,
            source_id,
            run_id,
            totals.with_error(error),
            engine_finish.kinds_after_failure(job, totals, after_run),
            job_attempt=job.attempts,
            meter=ctx.meter,
        )
        raise
    await engine_finish.succeed(
        env,
        source_id,
        run_id,
        totals.as_dict(),
        after_run,
        job_attempt=job.attempts,
        meter=ctx.meter,
    )


async def _batch(env: Env, ctx: Context) -> tuple[bool, bool]:
    """One ChangeBatch in one transaction. Returns (the connector has more, and the batch stood
    still: it has more at the checkpoint it started from)."""
    async with env.connect() as conn, conn.transaction():
        saved = await checkpoints.lock(conn, ctx.source_id, read_clock(env.clock))
        connector = known_binding.BoundConnector(ctx.connector, known_binding.in_batch(conn))
        batch = await connector.changes(ctx.source, None if saved is None else Checkpoint(saved))
        if len(batch.entries) > env.settings.sync_batch_size:
            raise BatchTooLarge()
        ctx.histories = batch.histories  # stored before the items, under the lock (M12-106)
        for collection, history in sorted(ctx.histories.items()):
            await histories.name_in_batch(conn, ctx.source_id, collection, history)
        for entry in batch.entries:
            if type(entry) is RefusedChange:
                await handle_refused(ctx, conn, entry)
            else:
                assert type(entry) is Change
                await handle(ctx, conn, entry)
        await flush(ctx, conn)
        following = batch.next_checkpoint.value
        if batch.refused:
            log_refused(ctx.source_id, len(batch.refused), batch.refused_fields())
        if ctx.failure is not None:  # the batch is not done: its checkpoint and note stay unwritten
            return True, False
        partial = batch.partial or await checkpoints.pass_partial(conn, ctx.source_id)
        now = read_clock(env.clock)
        await checkpoints.save(
            conn, ctx.source_id, following, now, pass_partial=partial and not batch.complete
        )
        if batch.complete:  # the pass ends with this batch: its outcome is the source's note
            await coverage.finish_pass(conn, ctx.source_id, partial, now)
            await history_reconcile.ask(conn, ctx.source_id, now, env.clock)
    more = not batch.complete
    return more, more and following == saved


async def _record(
    env: Env, run_id: UUID, counts: Counts, job_attempt: int, meter: FetchMeter
) -> None:
    fetched = meter.pending
    async with env.connect() as conn:
        if await runs.set_counts(
            conn, run_id, counts.as_dict(), job_attempt=job_attempt, fetched_bytes=fetched
        ):
            meter.wrote(fetched)
