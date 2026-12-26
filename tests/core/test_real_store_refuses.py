"""A real object store that refuses (``docs/work/M12-95.md`` criterion 9): a wrong key, a closed
port, and a server that takes the connection and does not answer.

Real PostgreSQL and object store, the real ``sync`` and ``reconcile`` handlers, and the real worker
for the lease; the source is the fake connector. The keys and the server are of this test alone.
Synthetic data only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import socket
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest

from brain.core.content_store import ContentStore
from brain.core.s3_content_store import S3ContentStore
from brain.testing import services
from tests.core.content_store_support import (
    S3Backdoor,
    new_bucket_name,
    provider,
    settings_for,
    write_secrets,
)
from tests.core.jobs_support import Ticker
from tests.core.limit_support import ALL, ONLY_H, is_current
from tests.core.retired_support import A1, B2, LOOSE, HoldRig, hold_rig
from tests.core.store_refusal_support import HANDLERS, Tries, grant, queued
from tests.core.test_run_sweep_live import WAIT, Offset, enqueue, job_of, until, worker

pytestmark = pytest.mark.anyio


@pytest.fixture
def bucket() -> Iterator[str]:
    name = new_bucket_name()
    backdoor = S3Backdoor(services.require(services.S3_ENDPOINT), name)
    backdoor.create_bucket()
    yield name
    backdoor.drop_bucket()


@pytest.fixture
async def hold(engine_url: str) -> AsyncIterator[HoldRig]:
    async with hold_rig(engine_url) as made:
        yield made


class Stores:
    """The object store of the test, with its key or a wrong one, at its port or another."""

    def __init__(self, hold: HoldRig, directory: Path, bucket: str) -> None:
        self.endpoint = services.require(services.S3_ENDPOINT)
        access, secret = (
            services.require(name) for name in (services.S3_ACCESS_KEY, services.S3_SECRET_KEY)
        )
        self.right = write_secrets(directory / "right", access, secret)
        self.wrong = write_secrets(directory / "wrong", access, "a-synthetic-key-of-nobody")
        self.hold, self.bucket = hold, bucket

    def use(self, *, wrong_key: bool = False, port: int | None = None) -> None:
        endpoint = self.endpoint if port is None else f"http://127.0.0.1:{port}"
        settings = settings_for(self.wrong if wrong_key else self.right, endpoint, self.bucket)
        store: ContentStore = S3ContentStore(settings, provider(self.hold.rig.url))
        self.hold.rig.env = dataclasses.replace(self.hold.rig.env, store=store)


@pytest.fixture
def stores(hold: HoldRig, tmp_path: Path, bucket: str) -> Stores:
    return Stores(hold, tmp_path, bucket)


def closed_port() -> int:
    """A port of the loopback that nobody listens at."""
    with socket.socket() as made:
        made.bind(("127.0.0.1", 0))
        return int(made.getsockname()[1])


async def move_the_source(hold: HoldRig) -> None:
    """New content for one item, before a withdrawal and a deletion."""
    grant(hold, B2, "g", "h")
    await hold.rig.sync()
    hold.edit(A1)
    grant(hold, B2, "h")
    hold.rig.backend.delete(LOOSE)


async def assert_withdrawn(hold: HoldRig) -> None:
    assert await hold.seen_by(B2) == ONLY_H
    assert await hold.deleted(LOOSE)
    assert not await is_current(hold, A1)
    assert await hold.seen_by(A1) == ALL


@pytest.mark.parametrize("how", ["wrong key", "closed port"])
@pytest.mark.parametrize("kind", HANDLERS)
async def test_the_first_attempt_writes_the_withdrawal_and_the_deletion(
    hold: HoldRig, stores: Stores, caplog: pytest.LogCaptureFixture, kind: str, how: str
) -> None:
    """The next attempt with the right key brings the content. No key, name or address is said."""
    await move_the_source(hold)
    port = closed_port() if how == "closed port" else None
    stores.use(wrong_key=how == "wrong key", port=port)
    tries = Tries(hold, kind)
    with caplog.at_level(logging.DEBUG, "brain"):
        await tries.fails()
    await assert_withdrawn(hold)
    said = " ".join(
        f"{r.getMessage()} {vars(r).get('fields')} {r.exc_info}" for r in caplog.records
    )
    for secret in ("CANARY", "127.0.0.1", stores.bucket, "sha256", "synthetic"):
        assert secret not in said
    stores.use()
    await tries.succeeds()
    assert await is_current(hold, A1)
    content = hold.rig.backend.items[A1].content
    [(stored,)] = await hold.rig.rows(
        "SELECT r.content_hash FROM assets a JOIN asset_revisions r "
        "ON r.id = a.current_revision_id WHERE a.external_id = %s",
        A1,
    )
    assert await hold.rig.env.store.get(stored) == content
    assert await queued(hold) == ["extract", "notify"]


class Mute:
    """Takes connections and reads what comes; it does not answer until ``released``, and then it
    closes every connection."""

    def __init__(self) -> None:
        self.reached, self.released = asyncio.Event(), asyncio.Event()
        self.port = 0

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reached.set()
        await self.released.wait()
        writer.close()


@asynccontextmanager
async def mute() -> AsyncIterator[Mute]:
    found = Mute()
    server = await asyncio.start_server(found.serve, "127.0.0.1", 0)
    found.port = server.sockets[0].getsockname()[1]
    try:
        yield found
    finally:
        found.released.set()
        server.close()


@pytest.mark.parametrize("kind", HANDLERS)
async def test_the_job_keeps_its_lease_while_the_store_does_not_answer(
    hold: HoldRig, stores: Stores, kind: str
) -> None:
    """The worker renews it at every beat of the test's clock, for longer than the lease itself and
    than the client waits; then the connection is closed and the attempt ends as a refusal."""
    await move_the_source(hold)
    clock, ticker = Offset(), Ticker()
    async with mute() as server:
        stores.use(port=server.port)
        job = await enqueue(hold.rig, kind, f"{kind}:mute", clock)

        async def waits() -> bool:
            return (await job_of(hold.rig, job)).state == "failed"

        async with worker(hold.rig, clock, ticker):
            await asyncio.wait_for(server.reached.wait(), WAIT)
            await ticker.waits(1)
            for beat in range(20):
                clock.shift += timedelta(seconds=10)
                ticker.tick()
                await ticker.waits(beat + 2)
                held = await job_of(hold.rig, job)
                assert held.state == "running"
                assert held.lease_until is not None
                assert held.lease_until > clock()
            server.released.set()
            await until(waits)
    ended = await job_of(hold.rig, job)
    assert (ended.attempts, ended.last_error) == (1, "ContentStoreUnavailable")
    await assert_withdrawn(hold)
