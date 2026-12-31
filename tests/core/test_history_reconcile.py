"""A new history asks for a reconcile (``docs/work/M12-106.md`` criteria 13 and 14).

Real PostgreSQL through the real handlers and the fake connector. The mutation a test turns red on
is in its docstring. Synthetic data only.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from brain.core import history_reconcile, jobs
from brain.core.connector_api import ConnectorError, RateLimited
from tests.core.engine_support import Rig, make_rig
from tests.core.history_support import asked, hold, name, stored

pytestmark = pytest.mark.anyio

NOON = datetime(2026, 3, 1, 12, 5, tzinfo=UTC)


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url) as made:
        made.clock.set(NOON)
        yield made


async def listed(rig: Rig, history: str | None = "h1") -> None:
    """One item of ``A``, synced, and a reconcile that ended whole."""
    hold(rig, "a", history, "c1")
    await rig.sync()
    await rig.reconcile()


async def done(rig: Rig, state: str = "succeeded") -> None:
    """The asked jobs are over, without their reconcile having run."""
    await rig.rows("UPDATE jobs SET state = %s WHERE state = 'queued'", state)


async def job(rig: Rig, state: str, last_error: str | None = None) -> None:
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        made = await jobs.enqueue(
            conn, "reconcile", {"source_id": str(rig.source_id)}, f"t:{state}", clock=rig.clock
        )
        lease = "'worker', now() + interval '1 hour'" if state == "running" else "NULL, NULL"
        await conn.execute(
            f"UPDATE jobs SET state = %s, last_error = %s, (lease_owner, lease_until) = ({lease}) "
            "WHERE id = %s",
            (state, last_error, made),
        )


async def test_a_new_history_asks_for_one_reconcile_an_hour(rig: Rig) -> None:
    """Red on: no job; a key without the hour."""
    await listed(rig)
    assert await asked(rig) == []
    name(rig, "h2")
    await rig.sync()
    assert await asked(rig) == [("queued", f"reconcile:{rig.source_id}:history:2026-03-01T12")]
    await done(rig, "dead")
    name(rig, "h3")
    await rig.sync()
    assert len(await asked(rig)) == 1  # the same hour
    rig.clock.set(NOON + timedelta(hours=1))
    await rig.sync()
    assert [key.rsplit(":", 1)[1] for _, key in await asked(rig)] == [
        "2026-03-01T12",
        "2026-03-01T13",
    ]


@pytest.mark.parametrize(
    ("state", "last_error"), [("queued", None), ("running", None), ("failed", "RateLimited")]
)
async def test_none_beside_a_reconcile_that_is_there(
    rig: Rig, state: str, last_error: str | None
) -> None:
    await listed(rig)
    await job(rig, state, last_error)
    name(rig, "h2")
    await rig.sync()
    assert await asked(rig) == []


async def test_none_for_a_first_history(rig: Rig) -> None:
    """Red on: a job for a first history; the first name does not count as listed."""
    await listed(rig, None)
    name(rig, "h1")
    await rig.sync()
    assert await stored(rig) == ("h1", "h1")
    assert await asked(rig) == []
    name(rig, "h1")
    await rig.sync()  # the same history
    assert await asked(rig) == []


async def test_none_for_a_first_history_of_a_new_collection_in_a_sync(rig: Rig) -> None:
    hold(rig, "a", "h1", "c1")
    await rig.sync()
    assert await stored(rig) == ("h1", "h1")
    assert await asked(rig) == []


async def test_none_for_a_retired_collection(rig: Rig) -> None:
    await listed(rig)
    await rig.rows("UPDATE collections SET retired_at = now()")
    name(rig, "h2")
    await rig.sync()
    assert await asked(rig) == []


async def test_one_and_no_more_where_the_listing_names_nothing(rig: Rig) -> None:
    """Red on: ``history_listed`` left alone where the listing names nothing."""
    await listed(rig)
    name(rig, "h2")
    await rig.sync()
    assert len(await asked(rig)) == 1
    await done(rig)
    name(rig, None)
    await rig.reconcile()
    assert await stored(rig) == ("h2", "h2")
    rig.clock.set(NOON + timedelta(hours=1))
    await rig.sync()
    assert len(await asked(rig)) == 1


async def test_the_reconcile_ends_the_asking(rig: Rig) -> None:
    await listed(rig)
    name(rig, "h2")
    await rig.sync()
    await done(rig)
    await rig.reconcile()
    assert await stored(rig) == ("h2", "h2")
    rig.clock.set(NOON + timedelta(hours=1))
    await rig.sync()
    assert len(await asked(rig)) == 1


@pytest.mark.parametrize("how", ["cut off in its listing", "rate limited at an item"])
async def test_again_after_a_reconcile_that_did_not_end_whole(rig: Rig, how: str) -> None:
    """Red on: ``history_listed`` written by a run that failed."""
    await listed(rig)
    name(rig, "h2")
    await rig.sync()
    await done(rig, "dead")
    if how == "cut off in its listing":
        rig.connector.hooks["discovered"] = _fail
    else:  # a new item that no sync brought, and whose fetch fails
        hold(rig, "c", "h2", "c1")
        rig.connector.fail_fetch["c"] = RateLimited()
    with pytest.raises((ConnectorError, RateLimited)):
        await rig.reconcile()
    rig.connector.hooks.clear()
    rig.connector.fail_fetch.clear()
    assert await stored(rig) == ("h2", "h1")
    rig.clock.set(NOON + timedelta(hours=1))
    await rig.sync()
    assert len(await asked(rig)) == 2


async def test_a_reconcile_that_sees_a_new_history_first_and_fails_lists_nothing(
    rig: Rig,
) -> None:
    """No sync has named ``h2``. Red on: ``history_listed`` written by a run that failed."""
    await listed(rig)
    name(rig, "h2")
    hold(rig, "c", "h2", "c1")
    rig.connector.fail_fetch["c"] = RateLimited()
    with pytest.raises(RateLimited):
        await rig.reconcile()
    assert await stored(rig) == ("h2", "h1")


async def _fail(*args: object) -> None:
    raise ConnectorError("the run ends here")


async def test_an_attempt_that_rolls_back_leaves_no_job(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await listed(rig)
    name(rig, "h2")
    real = history_reconcile.ask

    async def asks_and_dies(*args: object) -> None:
        await real(*args)  # type: ignore[arg-type]
        raise ConnectorError("the transaction ends here")

    monkeypatch.setattr(history_reconcile, "ask", asks_and_dies)
    with pytest.raises(ConnectorError):
        await rig.sync()
    assert await asked(rig) == []
    assert await stored(rig) == ("h1", "h1")


# --- criterion 14: what it deletes ----------------------------------------------------------------


async def test_the_asked_reconcile_deletes_what_no_sync_reported(rig: Rig) -> None:
    hold(rig, "b", "h1", "c1")
    await listed(rig)
    rig.backend.remove("b")  # a rewrite that the sync does not see
    name(rig, "h2")
    await rig.sync()
    ((deleted,),) = await rig.rows("SELECT deleted_at FROM assets WHERE external_id = 'b'")
    assert deleted is None
    assert len(await asked(rig)) == 1
    await rig.reconcile()
    ((deleted,),) = await rig.rows("SELECT deleted_at FROM assets WHERE external_id = 'b'")
    assert deleted is not None
