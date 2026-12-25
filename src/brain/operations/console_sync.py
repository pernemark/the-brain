"""The console's "Sync now" (``docs/work/M13-6.md`` decision 18): one job in the queue,
unless one waits there already."""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import uuid4

from brain.core import jobs
from brain.core.catalog import secret_bindings
from brain.core.catalog.sources import Source
from brain.core.connector_errors import RateLimited
from brain.core.scheduler import SYNC as SYNC_JOB
from brain.operations.console_actions import Actions, Answer, Ask, Done
from brain.operations.console_answer_calc import shown_time
from brain.operations.console_body_policy import NOT_ON
from brain.operations.onboard_source import Refused, locked
from brain.operations.read_snapshot import Connection

QUEUED: Final = 202
_WAITING: Final = (
    "SELECT EXISTS (SELECT 1 FROM jobs WHERE kind = %(kind)s AND payload->>'source_id' = %(id)s"
    " AND state IN ('queued', 'failed') AND (run_after <= %(now)s"
    " OR (state = 'failed' AND last_error = %(limited)s AND updated_at >= %(changed)s)))"
)


class ConsoleSync(Actions):
    async def sync(self, ask: Ask) -> Answer:
        """Queue a sync unless one waits. The row lock keeps two requests from both queueing."""

        async def action(conn: Connection) -> Done:
            row = await locked(conn, ask.id)
            if not row.enabled:
                raise Refused(NOT_ON, NOT_ON)
            now = self.clock()
            waiting = await self._waits(conn, row, now)
            if not waiting:
                payload = {"source_id": str(row.id)}  # the scheduler's own form
                key = f"{SYNC_JOB}:{row.id}:console:{uuid4()}"
                await jobs.enqueue(conn, SYNC_JOB, payload, key, clock=lambda: now)
            return Done(not waiting, now)

        done = await self.write(ask, action)
        return QUEUED, {"now": shown_time(done.now), "queued": done.changed}

    @staticmethod
    async def _waits(conn: Connection, source: Source, now: datetime) -> bool:
        """True when a sync of the locked source will start as soon as a worker is free, or waits
        for the end of the source's rate limit (``docs/work/M05-21.md`` decision 3). One that runs,
        or that waits for a later retry after another error, does not count.

        A wait after a limit does not count either once the operator has changed the source, or
        approved it again, after that failure: a new setting or credential may have a budget of its
        own. That compares two clocks: the change is stamped by the database, the failure by the
        worker. With the worker's clock ahead, a change made within the skew after the failure is
        not seen, and approving once more after that time helps. With it behind, a change made just
        before the failure counts as later, and one sync too many is queued, which meets the same
        limit. Neither shows anything to anyone.
        """
        bound = await secret_bindings.bound_at(conn, source.id)
        given = {
            "kind": SYNC_JOB,
            "id": str(source.id),
            "now": now,
            "limited": RateLimited.__name__,
            "changed": source.updated_at if bound is None else max(source.updated_at, bound),
        }
        cursor = await conn.execute(_WAITING, given)
        row = await cursor.fetchone()
        return row is not None and row[0] is True
