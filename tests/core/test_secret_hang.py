"""A secrets volume that hangs ends the jobs that need it, and nothing else (``docs/work/M12-66.md``
criterion 1). Real PostgreSQL and files, the real limit of 5 seconds. Synthetic data only."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from brain.core import engine
from brain.core.connector_api import SecretUnavailable
from tests.core.engine_support import Rig
from tests.core.secret_hang_support import (
    OLD,
    OLD_URL,
    Held,
    approved,
    asker,
    asking_rig,
    loop_gaps,
    new_source,
    run,
)
from tests.core.test_engine import enqueue, job_of, real_clock, wait_for

pytestmark = pytest.mark.anyio
PLACES = ("placed", "entered")
# What hangs, and the sources whose jobs that ends. Each entered credential is read only after the
# two directories were compared, so a dead BRAIN_SECRETS_DIR reaches both kinds.
HANGS = {
    "a file of BRAIN_SECRETS_DIR": ("read_secret_file", ("placed",)),
    "a file of BRAIN_SOURCE_SECRETS_DIR": ("read_source_secret_file", ("entered",)),
    "the whole BRAIN_SECRETS_DIR": (None, PLACES),
}


def hold(rig: Rig, monkeypatch: pytest.MonkeyPatch, function: str | None) -> Held:
    if function is None:
        return Held().directory(monkeypatch, rig.settings.secrets_dir)
    return Held().reads(monkeypatch, function)


@pytest.mark.parametrize("what", HANGS)
async def test_a_volume_that_hangs_ends_only_the_jobs_that_need_it(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The sync and the reconcile of one source ask for the same thread: the second waits for it
    within its own 5 seconds."""
    function, hit = HANGS[what]
    async with asking_rig(engine_url, tmp_path) as rig:
        asker(rig).strict = True
        ids = {place: await new_source(rig, place) for place in (*PLACES, None)}
        held = hold(rig, monkeypatch, function)

        async def timed(kind: str, place: str | None) -> float:
            started = time.monotonic()
            if place in hit:
                with pytest.raises(SecretUnavailable, match="missing or unreadable"):
                    await run(rig, kind, ids[place])
            else:
                await run(rig, kind, ids[place])
            return time.monotonic() - started

        try:
            async with loop_gaps() as gaps:
                stuck = [
                    asyncio.create_task(timed(kind, each))
                    for each in hit
                    for kind in ("sync", "reconcile")
                ]
                await held.arrived()
                for place in (*PLACES, None):
                    if place not in hit:
                        # A busy machine is slow at times; whoever waits for the volume, each time.
                        assert any([await timed("sync", place) < 1.0 for _ in range(3)])
                assert not any(task.done() for task in stuck)
                took = await asyncio.gather(*stuck)
            assert max(took) < 6.0
            assert max(gaps) < 0.25
        finally:
            held.release()
        before = len(asker(rig).asked)
        for place in hit:
            await run(rig, "sync", ids[place])
        # Each of the two new items is read a second time, asked for by itself (M12-104).
        calls = ("changes", "permissions_of", "permissions_of")
        assert asker(rig).asked[before:] == [(c, OLD_URL, OLD) for _ in hit for c in calls]


async def test_a_source_with_a_name_in_each_directory_waits_once(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both threads are at the dead ``BRAIN_SECRETS_DIR`` within the first 5 seconds."""
    async with asking_rig(engine_url, tmp_path) as rig:
        source_id = await new_source(rig, "entered")
        directory = rig.settings.source_secrets_dir
        assert directory is not None
        (entered,) = [path.name for path in directory.iterdir()]
        await approved(rig, "placed", entered, source_id=source_id)
        asker(rig).keys = ("credential_ref", "other_ref")
        held = hold(rig, monkeypatch, None)
        task = asyncio.create_task(run(rig, "sync", source_id))
        try:
            async with asyncio.timeout(4):
                while len(held.threads) < 2:
                    await asyncio.sleep(0.005)
        finally:
            held.release()
        await task
        # Two names, so two reads of the credential in each call: ``changes``, and the second read
        # of each of the two new items (M12-104).
        read = ("changes", OLD_URL, OLD), ("permissions_of", OLD_URL, OLD)
        assert asker(rig).asked == [read[0]] * 2 + [read[1]] * 4


async def test_the_worker_beats_and_stops_while_a_volume_hangs(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with asking_rig(engine_url, tmp_path) as rig:
        asker(rig).strict = True
        rig.source_id = await new_source(rig, "placed")
        held = hold(rig, monkeypatch, "read_secret_file")
        stuck = await enqueue(rig, "sync", "sync:stuck")
        stop = asyncio.Event()
        worker = asyncio.create_task(
            engine.run_worker(
                rig.env, stop, clock=real_clock, poll_seconds=0.01, heartbeat_seconds=0.1
            )
        )
        try:
            await held.arrived()
            started = time.monotonic()
            before = (await job_of(rig, stuck)).lease_until
            rig.source_id = await new_source(rig, None)  # the other runner takes its sync
            free = await enqueue(rig, "sync", "sync:free")
            await wait_for(rig, free, ("succeeded",), seconds=4)
            later = await job_of(rig, stuck)
            while later.state == "running" and later.lease_until == before:
                await asyncio.sleep(0.02)  # no beat yet; its state ends this at 5 seconds
                later = await job_of(rig, stuck)
            assert later.state == "running"
            assert before is not None
            assert later.lease_until is not None
            assert later.lease_until > before
            stop.set()
            await asyncio.wait_for(worker, 7)
            assert time.monotonic() - started < 6.5
        finally:
            held.release()
            stop.set()
            await worker
        ended = await job_of(rig, stuck)
        assert (ended.state, ended.last_error) == ("failed", "SecretUnavailable")


async def test_a_held_read_holds_no_database_connection(
    engine_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with asking_rig(engine_url, tmp_path) as rig:
        source_id = await new_source(rig, "placed")
        held = hold(rig, monkeypatch, "read_secret_file")
        task = asyncio.create_task(run(rig, "sync", source_id))
        try:
            await held.arrived()
            stats = rig.pool.get_stats()
            assert stats["pool_available"] == stats["pool_size"]
        finally:
            held.release()
        await task
