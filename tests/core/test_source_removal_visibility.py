"""A removed source is invisible at the first decision after the commit, and nothing runs for it
(M13-4 criterion 3). The decisions are ``brain.permissions``' own; the jobs run through the engine's
handlers. Real PostgreSQL, synthetic data only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from brain.core import engine, jobs, scheduler
from brain.core import service_identities as si
from brain.core.catalog.source_removal import remove
from brain.core.principals import Subject
from brain.permissions import evaluator
from brain.permissions.decision_cache import DecisionCache
from brain.permissions.permission_policy import Freshness
from brain.permissions.scope_policy import EffectiveScope, intersect
from tests.core.engine_support import Rig
from tests.permissions.support import user

pytestmark = pytest.mark.anyio
AConn = psycopg.AsyncConnection[Any]
FRESHNESS = Freshness(30 * 86_400)


async def callers(conn: AConn, rig: Rig) -> dict[str, tuple[Subject, EffectiveScope]]:
    """A user and a service identity that both hold the asset's group."""
    alice = user("alice", rig.principal("g"))
    name = f"svc-{rig.connector_type}"
    await si.upsert(conn, name)
    await si.set_principals(conn, name, [rig.principal("g")])
    await si.set_sources(conn, name, [rig.source_id])
    identity = await si.load(conn, name)
    return {
        "user": (alice, intersect(None, await evaluator.user_entitlement(conn, alice))),
        "service": (
            identity.subject(),
            intersect(None, await evaluator.service_entitlement(conn, identity)),
        ),
    }


async def test_the_content_is_invisible_at_the_first_decision_after_the_commit(rig: Rig) -> None:
    rig.add("a")
    await rig.sync()
    asset: UUID = (await rig.asset("a"))[0]
    async with (
        await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn,
        await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as remover,
    ):
        both = await callers(conn, rig)
        cache = DecisionCache(3600)

        async def seen(cached: DecisionCache | None) -> dict[str, tuple[bool, set[UUID]]]:
            return {
                kind: (
                    (
                        await evaluator.decide(
                            conn, subject, scope, asset, freshness=FRESHNESS, cache=cached
                        )
                    ).visible,
                    await evaluator.visible(
                        conn, subject, scope, [asset], freshness=FRESHNESS, cache=cached
                    ),
                )
                for kind, (subject, scope) in both.items()
            }

        everything = {"user": (True, {asset}), "service": (True, {asset})}
        nothing: dict[str, tuple[bool, set[UUID]]] = {
            "user": (False, set()),
            "service": (False, set()),
        }
        assert await seen(cache) == everything
        assert len(cache) == 2  # warm
        async with remover.transaction():
            await remove(remover, rig.source_id)
            assert await seen(cache) == everything  # not committed yet
        # The scopes are those of before the removal: the asset's own check refuses it.
        assert await seen(cache) == nothing
        assert await seen(None) == nothing
        for _, scope in (await callers(conn, rig)).values():
            assert rig.source_id not in scope.sources


async def test_nothing_is_scheduled_and_a_queued_job_ends_without_work(rig: Rig) -> None:
    rig.add("a")
    now = datetime.now(UTC)
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        queued = await scheduler.tick(conn, now, FRESHNESS)
        assert {job.kind for job in queued} == {"sync", "reconcile"}
        await remove(conn, rig.source_id)
        assert await scheduler.tick(conn, now + timedelta(days=2), FRESHNESS) == []

        handlers = engine.handlers(rig.env)
        ended = 0
        while (job := await jobs.lease(conn, "test", None, 60)) is not None:
            await handlers[job.kind](job)
            await jobs.complete(conn, job)
            ended += 1
        assert ended == 2
    called = rig.connector
    assert (called.checkpoints, called.fetched, called.permission_reads) == ([], [], [])
    assert await rig.rows("SELECT 1 FROM sync_runs") == []
    assert await rig.rows("SELECT 1 FROM assets") == []
    assert await rig.rows("SELECT DISTINCT state FROM jobs") == [("succeeded",)]
