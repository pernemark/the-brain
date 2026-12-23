"""The bytes a run fetched (M12-21 criteria 7 to 9). Real PostgreSQL, the real ``sync`` and
``reconcile`` handlers, the fake connector and store. Synthetic content.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest

from brain.core import engine_finish, ingest, pipeline_trigger, reconcile, reconcile_write
from brain.core.catalog import checkpoints, runs
from brain.core.connector_api import (
    ConnectorError,
    ItemDenied,
    ItemGone,
    ItemTooLarge,
    RateLimited,
)
from brain.core.engine_errors import NoProgress, RunAbandoned
from brain.core.item_reads import FetchMeter
from tests.core.engine_support import Rig, make_job, make_rig
from tests.core.test_ingest_progress import Scripted, change, stand

pytestmark = pytest.mark.anyio

CONTENT = {"a": b"aaaa", "b": b"bbbbbbb", "c": b"cc", "d": b"ddddddddddd", "e": b"eeeee"}


@pytest.fixture
async def rig(engine_url: str) -> AsyncIterator[Rig]:
    async with make_rig(engine_url, connector_cls=Scripted, page_size=2, sync_batch_size=2) as made:
        yield made


def seed(rig: Rig, *items: str) -> None:
    for ext in items:
        rig.add(ext, CONTENT.get(ext, b"same"))


async def fetched(rig: Rig) -> list[int]:
    """``fetched_bytes`` of every run, oldest first."""
    found = await rig.rows(
        "SELECT fetched_bytes FROM sync_runs WHERE source_id = %s ORDER BY started_at, id",
        rig.source_id,
    )
    return [row[0] for row in found]


def size(*items: str) -> int:
    return sum(len(CONTENT[item]) for item in items)


async def test_every_batch_adds_what_was_fetched(rig: Rig) -> None:
    seed(rig, "a", "b", "c", "d", "e")
    seen: list[list[int]] = []

    async def read(*args: Any) -> None:
        seen.append(await fetched(rig))

    rig.connector.hooks["changes"] = read  # at the start of each batch
    await rig.sync()
    assert seen == [[0], [size("a", "b")], [size("a", "b", "c", "d")]]
    assert await fetched(rig) == [size(*"abcde")]


async def test_content_the_store_already_holds_counts(rig: Rig) -> None:
    for ext in ("x", "y"):
        rig.add(ext, b"same")
    await rig.sync()
    assert await fetched(rig) == [8]


@pytest.mark.parametrize("error", [ItemDenied(), ItemGone(), ItemTooLarge(), ConnectorError("x")])
async def test_a_fetch_that_returns_nothing_adds_nothing(rig: Rig, error: Exception) -> None:
    seed(rig, "a", "b")
    rig.connector.fail_fetch["b"] = error
    await rig.sync()
    assert await fetched(rig) == [size("a")]


async def test_what_the_store_refused_was_fetched(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(rig, "a")

    async def refuse(data: bytes, media_type: str) -> Any:
        raise OSError("synthetic")

    monkeypatch.setattr(rig.store, "put", refuse)
    with pytest.raises(OSError, match="synthetic"):
        await rig.sync()
    assert await fetched(rig) == [size("a")]


async def test_a_rolled_back_batch_keeps_its_fetches(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(rig, "a", "b", "c", "d")
    real, calls = checkpoints.save, 0

    async def save(*args: Any, **kwargs: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic")
        await real(*args, **kwargs)

    monkeypatch.setattr(checkpoints, "save", save)
    with pytest.raises(OSError, match="synthetic"):
        await rig.sync()
    assert await fetched(rig) == [size(*"abcd")]
    assert [status for _, status, _ in await rig.runs()] == ["failed"]


async def test_a_rate_limit_counts_nothing_twice(rig: Rig) -> None:
    seed(rig, "a", "b", "c", "d")
    rig.connector.fail_fetch["d"] = RateLimited(1)
    with pytest.raises(RateLimited):
        await rig.sync()
    assert await fetched(rig) == [size("a", "b", "c")]


async def test_a_run_without_progress_counts_nothing_twice(rig: Rig) -> None:
    seed(rig, "a", "b")
    await rig.sync()
    connector = rig.connector
    assert isinstance(connector, Scripted)
    connector.script = lambda at, call: stand(at, change(rig, "a", f"k{call}"))
    with pytest.raises(NoProgress):
        await rig.sync()
    assert await fetched(rig) == [size("a", "b"), 2 * size("a")]


async def test_a_write_of_the_run_that_raised_leaves_the_bytes_for_the_next(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(rig, "a", "b")

    async def lost(*args: Any, **kwargs: Any) -> bool:
        raise OSError("synthetic")

    monkeypatch.setattr(runs, "set_counts", lost)
    with pytest.raises(OSError, match="synthetic"):
        await rig.sync()
    assert await fetched(rig) == [size("a", "b")]


async def test_a_succeed_that_rolls_back_adds_the_bytes_once(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("synthetic")

    monkeypatch.setattr(pipeline_trigger, "enqueue_after_run", refuse)
    seed(rig, "a")
    with pytest.raises(OSError, match="synthetic"):
        await ingest.sync(rig.env, make_job("sync", rig.source_id), after_run=("extract",))
    async with rig.env.connect() as conn:  # a run whose bytes are still pending at its end
        run_id = await runs.start(
            conn, rig.source_id, "incremental", rig.clock(), job_key="k", job_attempt=1
        )
    meter = FetchMeter(fetched=10)
    with pytest.raises(OSError, match="synthetic"):
        await engine_finish.succeed(
            rig.env, rig.source_id, run_id, {}, ("extract",), job_attempt=1, meter=meter
        )
    assert await fetched(rig) == [size("a"), 10]
    assert meter.pending == 0


async def test_a_retried_reconcile_has_the_sum_of_both_attempts(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(rig, "a", "b", "c", "d")
    job = make_job("reconcile", rig.source_id, "reconcile:synthetic")
    real, calls = reconcile_write.write_unit, 0

    async def write(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 3:  # the second slice
            raise OSError("synthetic")
        await real(*args)

    monkeypatch.setattr("brain.core.reconcile.write_unit", write)
    with pytest.raises(OSError, match="synthetic"):
        await reconcile.reconcile(rig.env, job)
    assert await fetched(rig) == [size(*"abcd")]
    monkeypatch.setattr("brain.core.reconcile.write_unit", real)
    rig.connector.fetched.clear()
    await reconcile.reconcile(rig.env, replace(job, attempts=2))
    assert sorted(rig.connector.fetched) == ["c", "d"]
    assert await fetched(rig) == [size(*"abcd") + size("c", "d")]


@pytest.mark.parametrize(
    "change_run",
    [
        "UPDATE sync_runs SET status = 'failed', finished_at = now() WHERE source_id = %s",
        "UPDATE sync_runs SET job_attempt = 2 WHERE source_id = %s",
    ],
    ids=["swept", "taken over"],
)
async def test_a_late_writer_changes_no_bytes(rig: Rig, change_run: str) -> None:
    seed(rig, "a", "b", "c", "d")
    calls = 0

    async def take(*args: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:  # after the first batch wrote its bytes
            await rig.rows(change_run, rig.source_id)

    rig.connector.hooks["changes"] = take
    with pytest.raises(RunAbandoned):
        await rig.sync()
    assert await fetched(rig) == [size("a", "b")]
