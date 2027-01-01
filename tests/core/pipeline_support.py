"""Helpers for the pipeline tests (M04-11): runs with registered kinds and the trigger invariant.

Synthetic data only. ``track`` records which kinds a rig's runs trigger, and ``check_invariant``
(an autouse fixture of the test files) requires that every ``pipeline:`` job names a ``succeeded``
run of that rig and that every ``succeeded`` run has exactly one job per tracked kind. One failed
run may have them as well, all or none (``docs/work/M12-95.md`` decision 4): that of the last
attempt of a job, which left an item without its new content (``not_stored``) or a question open at
a limit (``left_open``, ``docs/work/M12-127.md``).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from brain.core import ingest, reconcile
from tests.core.engine_support import Rig, make_job

KINDS = ("extract", "notify")
TRACKED: list[tuple[Rig, tuple[str, ...]]] = []


def track(rig: Rig, kinds: tuple[str, ...] = KINDS) -> None:
    TRACKED.append((rig, kinds))


async def sync(rig: Rig, key: str | None = None, kinds: tuple[str, ...] = KINDS) -> None:
    track(rig, kinds)
    await ingest.sync(rig.env, make_job("sync", rig.source_id, key), after_run=kinds)


async def reconcile_run(rig: Rig, key: str | None = None, kinds: tuple[str, ...] = KINDS) -> None:
    track(rig, kinds)
    await reconcile.reconcile(rig.env, make_job("reconcile", rig.source_id, key), after_run=kinds)


async def triggers(rig: Rig) -> list[tuple[str, str, dict[str, Any], str, int]]:
    """(kind, key, payload, state, attempts) of every ``pipeline:`` job, by kind and key."""
    found = await rig.rows(
        "SELECT kind, idempotency_key, payload, state, attempts FROM jobs "
        "WHERE starts_with(idempotency_key, 'pipeline:') ORDER BY kind, idempotency_key"
    )
    return [(r[0], r[1], r[2], r[3], r[4]) for r in found]


async def run_ids(rig: Rig, status: str | None = None) -> list[UUID]:
    found = await rig.rows(
        "SELECT id FROM sync_runs WHERE source_id = %s AND (%s::text IS NULL OR status = %s) "
        "ORDER BY started_at, id",
        rig.source_id,
        status,
        status,
    )
    return [UUID(str(r[0])) for r in found]


async def last_attempts_that_may(rig: Rig) -> set[str]:
    """The failed runs that may trigger. A job of these tests has five attempts."""
    found = await rig.rows(
        "SELECT id FROM sync_runs WHERE source_id = %s AND status = 'failed' AND job_attempt = 5 "
        "AND (counts ? 'not_stored' OR counts ? 'left_open')",
        rig.source_id,
    )
    return {str(row[0]) for row in found}


async def check_failed(rig: Rig) -> None:
    """No failed run has triggers but the one that may."""
    named = {payload["run_id"] for _, _, payload, _, _ in await triggers(rig)}
    may = {str(run) for run in await run_ids(rig, "succeeded")} | await last_attempts_that_may(rig)
    assert named <= may, "a trigger without its succeeded run"


async def check_invariant() -> None:
    for rig, kinds in TRACKED:
        succeeded = {str(run) for run in await run_ids(rig, "succeeded")}
        jobs = await triggers(rig)
        triggered = {payload["run_id"] for _, _, payload, _, _ in jobs}
        others = triggered - succeeded
        await check_failed(rig)
        for run in succeeded | others:
            assert sorted(j[0] for j in jobs if j[2]["run_id"] == run) == sorted(kinds), run
