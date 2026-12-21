"""Helpers for the pipeline tests (M04-11): runs with registered kinds and the trigger invariant.

Synthetic data only. ``track`` records which kinds a rig's runs trigger, and ``check_invariant``
(an autouse fixture of the test files) requires that every ``pipeline:`` job names a ``succeeded``
run of that rig and that every ``succeeded`` run has exactly one job per tracked kind.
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


async def check_invariant() -> None:
    for rig, kinds in TRACKED:
        succeeded = {str(run) for run in await run_ids(rig, "succeeded")}
        jobs = await triggers(rig)
        for _, _, payload, _, _ in jobs:
            assert payload["run_id"] in succeeded, "a trigger without its succeeded run"
        for run in succeeded:
            assert sorted(j[0] for j in jobs if j[2]["run_id"] == run) == sorted(kinds), run
