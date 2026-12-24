"""The last purge as metrics, read at scrape time (M12-24, ``docs/work/M12-24.md`` decision 4).

One read of ``purge_record``, on the scrape's connection, inside its snapshot, after the operator
check. No item table is read: the numbers are those the purge command recorded.

Without a retention policy in this process there is one sample, the policy's, and no read, so that
no alert on the others can fire. A value that was never recorded has no sample.

What leaves: times and counts, with the fixed labels ``kind`` and ``state``. No source label.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Final

from brain.operations.catalog_metrics import CatalogValueRefused, query_rows
from brain.operations.exposition_calc import Family
from brain.operations.metric_samples import Sample
from brain.operations.read_snapshot import Connection

POLICY: Final = "brain_purge_policy_set"
LAST_SUCCESS: Final = "brain_purge_last_success_timestamp_seconds"
LAST_RUN: Final = "brain_purge_last_run_timestamp_seconds"
FAILED_STEPS: Final = "brain_purge_last_run_failed_steps"
ITEMS: Final = "brain_purge_items"
# The values of ``kind``, in the order of the columns of each state.
KINDS: Final = ("deleted", "retired", "removed_source")
STATES: Final = ("due", "left")

FAMILIES: Final = (
    Family(POLICY, "gauge", "1 when this process has a retention window for the purge, else 0."),
    Family(LAST_SUCCESS, "gauge", "When the last purge without a failed step was recorded."),
    Family(LAST_RUN, "gauge", "When the last recorded purge ended."),
    Family(FAILED_STEPS, "gauge", "Failed or busy steps of the last recorded purge."),
    Family(ITEMS, "gauge", "Items of the last recorded purge: due at its start, left at its end."),
)

QUERY: Final = (
    "SELECT last_success_at, finished_at, failed_steps, due_deleted, due_retired, due_removed,"
    " left_deleted, left_retired, left_removed FROM purge_record"
)


def _time(value: object) -> float:
    if not isinstance(value, datetime):
        raise CatalogValueRefused("a catalog time is not a timestamp")
    return value.timestamp()


def _count(value: object) -> int:
    if type(value) is not int:
        raise CatalogValueRefused("a catalog number is not of its column's type")
    return value


async def purge_samples(conn: Connection, policy_set: bool) -> Sequence[Sample]:
    """Every purge sample, read on ``conn`` (already inside the scrape's snapshot)."""
    found: list[Sample] = [(POLICY, (), int(policy_set))]
    if not policy_set:
        return found
    for last_success, finished, failed, *counts in await query_rows(conn, QUERY, {}):
        if last_success is not None:
            found.append((LAST_SUCCESS, (), _time(last_success)))
        found.append((LAST_RUN, (), _time(finished)))
        found.append((FAILED_STEPS, (), _count(failed)))
        labels = [(("kind", kind), ("state", state)) for state in STATES for kind in KINDS]
        found.extend(
            (ITEMS, pair, _count(value)) for pair, value in zip(labels, counts, strict=True)
        )
    return found
