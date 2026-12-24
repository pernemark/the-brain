"""One source, one job: what a runner of the engine may not lease (``docs/work/M12-51.md``).

``brain.core.jobs.lease(..., per_source=True)`` adds these rules, as SQL, to what is due:

- no ``sync`` and no ``reconcile`` of a source while another of either is ``running`` under a lease
  that has not ended;
- no ``sync`` of a source whose ``reconcile`` has been due for :data:`RECONCILE_WAIT` or longer
  (by its ``run_after``), so that syncs do not pass a reconcile over for ever. A ``running``
  reconcile whose lease has ended is due too. One with no attempt left is not: it is only waiting
  to be set ``dead``.

A job without a ``source_id`` in its payload is never held. The caller makes sure that two leases
of one process do not run at once (``brain.core.worker``): each reads what was committed before it.
"""

from __future__ import annotations

from datetime import timedelta

SYNC = "sync"
RECONCILE = "reconcile"
RECONCILE_WAIT = timedelta(hours=1)

_SOURCE_KINDS = f"('{SYNC}', '{RECONCILE}')"

# Read through ``jobs_expired_lease_idx``: the running jobs.
_BUSY = (
    "SELECT payload->>'source_id' FROM jobs WHERE state = 'running' AND lease_until > %(now)s "
    f"AND kind IN {_SOURCE_KINDS} AND payload->>'source_id' IS NOT NULL"
)
# Read through ``jobs_due_idx``: the live jobs that were due before ``%(overdue)s``.
_OVERDUE = (
    "SELECT payload->>'source_id' FROM jobs WHERE state IN ('queued', 'failed', 'running') "
    f"AND run_after <= %(overdue)s AND kind = '{RECONCILE}' AND attempts < max_attempts "
    "AND (state <> 'running' OR lease_until <= %(now)s) AND payload->>'source_id' IS NOT NULL"
)
# To be added to the condition on ``jobs`` with AND. A NULL source is in no list.
NOT_HELD = (
    f"NOT (kind IN {_SOURCE_KINDS} AND coalesce(payload->>'source_id' IN ({_BUSY}), false)) "
    f"AND NOT (kind = '{SYNC}' AND coalesce(payload->>'source_id' IN ({_OVERDUE}), false))"
)
