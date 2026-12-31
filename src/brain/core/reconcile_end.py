"""The last write of a reconcile that ended whole, about the source as a whole, not one item
(``brain.core.reconcile``)."""

from __future__ import annotations

from collections.abc import Mapping

from brain.core import coverage
from brain.core.catalog import checkpoints, histories
from brain.core.engine_env import Env
from brain.core.job_types import read_clock
from brain.core.reconcile_unit import Writer


async def pass_note(env: Env, w: Writer, partial: bool, names: Mapping[str, str]) -> None:
    """The source's pass note and the histories this run listed (M12-106: where its listing names
    none for a collection, the one of its snapshot), after the last write: a run that failed before
    writes neither."""
    async with env.connect() as conn, conn.transaction():
        now = read_clock(env.clock)
        await checkpoints.lock(conn, w.source_id, now)
        await coverage.finish_pass(conn, w.source_id, partial, now)
        await histories.listed_whole(conn, w.source_id, names)
