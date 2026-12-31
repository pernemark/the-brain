"""The last write of a reconcile that ended whole, about the source as a whole, not one item
(``brain.core.reconcile``)."""

from __future__ import annotations

from brain.core import coverage
from brain.core.catalog import checkpoints
from brain.core.engine_env import Env
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Writer


async def pass_note(env: Env, w: Writer, partial: bool) -> None:
    """The source's pass note, after the last write: a run that failed before writes none."""
    async with env.connect() as conn, conn.transaction():
        now = read_clock(env.clock)
        await checkpoints.lock(conn, w.source_id, now)
        await coverage.finish_pass(conn, w.source_id, partial, now)
