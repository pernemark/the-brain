"""The rights that a restored database brings back (``docs/work/M12-84.md`` criteria 3 and 5): with
every source off nobody sees anything, however fresh the evidence is, and the SQL of step 7 of the
guide "After a restore" says which sources would still be shown by the rights of the backup. The SQL
is read out of the guide.

Real PostgreSQL through the real ``sync`` and ``reconcile`` handlers, the fake connector; the
evaluator of ``brain.permissions`` says who sees an item. Synthetic data only. The rig's clock runs
an hour behind, so the time that the operator notes is taken from it.

Mutation, red: ``started_at`` of the run in place of the rights.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path

import psycopg
import pytest

from brain.core import reconcile
from brain.core.connector_api import ConnectorError, RateLimited
from brain.core.job_types import Job
from brain.operations import decisions_commands
from tests.core.engine_support import make_job
from tests.core.limit_support import ALL, ONLY_H, SourceLimit, batch, last_run, run_sync
from tests.core.retired_support import (
    A1,
    A2_PUBLIC,
    B1,
    B2,
    HOLD_SRC,
    LOOSE,
    OTHER_SRC,
    HoldRig,
    hold_rig,
)

pytestmark = pytest.mark.anyio
GUIDE = Path(__file__).resolve().parents[2] / "docs" / "developer-commands.md"
QUERY = re.compile(r"```sql\n\s*(SELECT s\.name, count\(\*\) FROM sources s [^;]*);\n\s*```")
ITEMS = (A1, A2_PUBLIC, B1, B2, LOOSE)
REVOKED = B1


@pytest.fixture
async def hold(db_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(db_url) as made:
        yield made


class Restored:
    """The database of the backup, and the operator who noted the time at step 7."""

    def __init__(self, hold: HoldRig) -> None:
        self.hold = hold
        self.limit = SourceLimit(hold)
        self.note()
        (self.query,) = QUERY.findall(GUIDE.read_text(encoding="utf-8"))
        assert self.query.count("'TIME'") == 1

    def note(self) -> None:
        """``SELECT now()`` of step 7, by the clocks of both rigs."""
        other = self.hold.other.env.clock()
        while (now := self.hold.rig.env.clock()) <= other:
            pass
        self.noted = now

    async def named(self) -> dict[str, int]:
        """The sources that the guide's SQL names, with their items."""
        query = self.query.replace("'TIME'", f"'{self.noted.isoformat()}'")
        return dict(await self.hold.rig.rows(query))

    async def reconcile(self, job: Job, budget: int | None = None, attempt: int = 1) -> bool:
        """One attempt, which may read ``budget`` times; whether it ended well."""
        self.limit.reset(budget=budget)
        env = self.hold.rig.env
        try:
            await reconcile.reconcile(env, dataclasses.replace(job, attempts=attempt), after_run=())
        except RateLimited:
            assert (await last_run(self.hold))[0] == "failed"
            return False
        assert (await last_run(self.hold))[0] == "succeeded"
        return True

    def job(self) -> Job:
        job = make_job("reconcile", self.hold.rig.source_id)
        return dataclasses.replace(job, created_at=self.hold.rig.env.clock())


async def switch(hold: HoldRig, name: str, *, on: bool) -> None:
    await hold.rig.rows("UPDATE sources SET enabled = %s WHERE name = %s RETURNING 1", on, name)


async def test_with_every_source_off_nobody_sees_an_item(hold: HoldRig) -> None:
    """Criterion 3: the rights in the database are fresh, and let everybody in."""
    for item in ITEMS:
        assert await hold.seen_by(item) == ALL
    await hold.rig.rows("DELETE FROM sources WHERE name LIKE 'rig-%%' RETURNING 1")
    async with await psycopg.AsyncConnection.connect(hold.rig.url, autocommit=True) as conn:
        done = await decisions_commands.sources_off(conn)
    assert done.names == [HOLD_SRC, OTHER_SRC]
    for item in ITEMS:
        assert await hold.seen_by(item) == []


async def test_a_run_that_is_taken_up_again_leaves_the_source_named(hold: HoldRig) -> None:
    """The case of the Security review of PR #703. The run began after the noted time, succeeded and
    is not partial; the right that was withdrawn since still holds."""
    await switch(hold, OTHER_SRC, on=False)
    world = Restored(hold)
    job = world.job()
    assert not await world.reconcile(job, budget=3)  # under way when the backup was made
    read = [item for method, item in world.limit.answered if method == "permissions"]
    assert len(read) == 3
    revoked = read[0]
    before_revoke = await hold.seen_by(revoked)
    hold.quietly(partial(setattr, hold.rig.backend.items[revoked], "principals", ()))
    world.note()

    assert await world.reconcile(job, budget=2, attempt=2)
    ((started_at, partial_pass),) = await hold.rig.rows(
        "SELECT r.started_at, c.partial FROM sync_runs r JOIN coverage_sources c "
        "USING (source_id) WHERE r.source_id = %s ORDER BY r.started_at DESC LIMIT 1",
        hold.rig.source_id,
    )
    assert started_at > world.noted
    assert partial_pass is False
    assert await hold.seen_by(revoked) == before_revoke
    assert await world.named() == {HOLD_SRC: 3}

    assert await world.reconcile(world.job())
    assert await world.named() == {}
    assert await hold.seen_by(revoked) == []


@pytest.mark.parametrize("sync_after", [False, True])
async def test_a_run_that_ends_at_a_limit_leaves_the_source_named(
    hold: HoldRig, sync_after: bool
) -> None:
    """Also when a sync that is not partial follows it: the gap report then says nothing."""
    await switch(hold, OTHER_SRC, on=False)
    world = Restored(hold)
    hold.rig.backend.items[REVOKED].principals = (hold.rig.principal("h"),)
    world.note()
    assert await world.named() == {HOLD_SRC: len(ITEMS)}
    assert not await world.reconcile(world.job(), budget=2)
    if sync_after:
        world.limit.reset()
        await run_sync(hold, batch())
        assert await hold.rig.one(
            "SELECT NOT partial FROM coverage_sources WHERE source_id = %s", hold.rig.source_id
        )
    assert await world.named() == {HOLD_SRC: len(ITEMS) - 2}
    assert await world.reconcile(world.job())
    assert await world.named() == {}
    assert await hold.seen_by(REVOKED) == ONLY_H


async def test_a_run_that_fails_half_way_leaves_the_source_named(hold: HoldRig) -> None:
    await switch(hold, OTHER_SRC, on=False)
    world = Restored(hold)

    async def broken(external_id: str) -> None:
        raise RuntimeError(external_id)

    world.note()
    hold.connector.hooks["discover"] = broken
    with pytest.raises(ConnectorError):
        await world.reconcile(world.job())
    assert (await last_run(hold))[0] == "failed"
    assert await world.named() == {HOLD_SRC: len(ITEMS)}


async def test_what_nobody_sees_is_not_counted(hold: HoldRig) -> None:
    """A retired collection, a source that is off, a deleted item and unknown rights."""
    world = Restored(hold)
    world.note()
    assert await world.named() == {HOLD_SRC: 5, OTHER_SRC: 1}
    await switch(hold, OTHER_SRC, on=False)
    assert await world.named() == {HOLD_SRC: 5}
    await hold.retire("A")
    assert await world.named() == {HOLD_SRC: 3}
    await hold.rig.rows(
        "UPDATE assets SET deleted_at = now() WHERE external_id = %s RETURNING 1", LOOSE
    )
    assert await world.named() == {HOLD_SRC: 2}
    await switch(hold, HOLD_SRC, on=False)
    assert await world.named() == {}


async def test_a_source_without_items_is_not_named_before_its_first_reconcile(
    hold: HoldRig,
) -> None:
    """Why the guide asks for a reconcile that succeeded as well."""
    await switch(hold, OTHER_SRC, on=False)
    for table in ("coverage_items", "assets"):
        key = "asset_id" if table == "coverage_items" else "id"
        await hold.rig.rows(
            f"DELETE FROM {table} WHERE {key} IN (SELECT id FROM assets WHERE source_id = %s) "
            "RETURNING 1",
            hold.rig.source_id,
        )
    world = Restored(hold)
    assert await world.named() == {}
    assert (
        await hold.rig.one(
            "SELECT count(*) FROM sync_runs WHERE source_id = %s AND kind = 'reconcile'",
            hold.rig.source_id,
        )
        == 0
    )
    assert await world.reconcile(world.job())
    assert await world.named() == {}
    assert await hold.seen_by(REVOKED) == ALL
