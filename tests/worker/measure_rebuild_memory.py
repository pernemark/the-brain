"""The memory of the worker's process while it carries out a rebuild of the index with a sync beside
it (``docs/work/M13-21.md`` criterion 12). Not collected by CI: the name is no ``test_*.py``; run
it by hand with the ``BRAIN_TEST_*`` services::

    uv run python -m tests.worker.measure_rebuild_memory [ITEMS] [SYNCED]

A catalog of ``ITEMS`` (5000) items, 4 kB of text each and one in 250 a megabyte, in a real object
store, with vectors of 768 numbers from a stand-in; the worker as its entry point runs it, with all
its connectors, and one of ``SYNCED`` (1000) items of 20 kB whose sync runs meanwhile. It prints
the memory of the process alone, without its children, in MiB. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import functools
import os
import random
import signal
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg

from brain.core import db
from brain.core.catalog import sources
from brain.core.s3_content_store import S3ContentStore
from brain.testing import netguard, services
from brain.testing.embeddings_stand_in import EmbeddingsStandIn
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.testing.postgres import temporary_database
from brain.worker import composition, main
from brain.worker.connectors import CONNECTORS
from tests.core.content_store_support import new_bucket_name, raw_client
from tests.search.support import World, lines
from tests.worker.request_support import REBUILD, Site, report
from tests.worker.support import database_fields, enqueue, state_of, store_secrets
from tests.worker.test_main import started

DIMENSION = 768
WORDS = [f"word{number}" for number in range(3000)]
WRITERS = 8


def text(rng: random.Random, size: int) -> list[str]:
    """Lines of about 100 characters, ``size`` in all."""
    return [" ".join(rng.choices(WORDS, k=13)) for _ in range(max(1, size // 100))]


def child(connector_type: str, items: int) -> int:
    """The worker's process: its entry point with one connector more."""
    netguard.install()
    rng = random.Random(1)
    backend = FakeBackend()
    for number in range(items):
        body = "\n".join(text(rng, 20_000)).encode()
        backend.add(f"s{number}", f"docs/{number}.txt", body, principals=[f"{connector_type}:g/a"])
    made = FakeConnector(
        backend, connector_type=connector_type, principal_namespaces=frozenset({connector_type})
    )
    composition.run = functools.partial(
        composition.run, connectors=(*CONNECTORS, (connector_type, lambda: made))
    )
    return main.main([])


@contextmanager
def bucket() -> Iterator[str]:
    client = raw_client(
        *(services.require(services.S3_ENDPOINT), services.require(services.S3_ACCESS_KEY)),
        services.require(services.S3_SECRET_KEY),
    )
    name = new_bucket_name()
    client.create_bucket(Bucket=name)
    try:
        yield name
    finally:
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=name):
            for item in page.get("Contents", []):
                client.delete_object(Bucket=name, Key=item["Key"])
        client.delete_bucket(Bucket=name)


def memory(pid: int, name: str) -> float:
    status = Path(f"/proc/{pid}/status").read_text(encoding="utf-8")
    return int(status.split(f"{name}:")[1].split()[0]) / 1024


async def filled(world: World, items: int) -> None:
    source = await world.source()
    rng = random.Random(2)
    waiting = list(range(items))

    async def writer() -> None:
        while waiting:
            number = waiting.pop()
            size = 1_000_000 if number % 250 == 0 else 4_000
            document = lines(*text(rng, size))
            await world.add(source, f"i{number}", document, title=f"Item {number}")

    await asyncio.gather(*(writer() for _ in range(WRITERS)))


async def measured(url: str, directory: Path, items: int, synced: int) -> None:
    site = Site(url, directory)
    world = site.world
    await site.identities()
    with bucket() as name, EmbeddingsStandIn(DIMENSION) as embeddings:
        secrets = directory / "own-secrets"
        secrets.mkdir()
        fields: dict[str, Any] = {
            **database_fields(url, secrets),
            "content_store_endpoint": services.require(services.S3_ENDPOINT),
            "content_store_bucket": name,
            "content_store_region": "us-east-1",
        }
        store = (services.require(services.S3_ACCESS_KEY), services.require(services.S3_SECRET_KEY))
        store_secrets(secrets, *store)
        settings = world.make_settings(**fields)
        pool = db.Database(settings)
        await pool.open()
        world.store = S3ContentStore(settings, pool.connection)  # type: ignore[assignment]
        await filled(world, items)
        await pool.close()
        print(f"{items} items are in the catalog", flush=True)

        kind = f"m{uuid4().hex[:8]}"
        environment = {
            **site.environment(),
            "BRAIN_SECRETS_DIR": str(secrets),
            "BRAIN_CONTENT_STORE_ENDPOINT": fields["content_store_endpoint"],
            "BRAIN_CONTENT_STORE_BUCKET": name,
            "BRAIN_CONTENT_STORE_REGION": "us-east-1",
            "BRAIN_EMBEDDINGS_ENDPOINT": embeddings.url,
            "BRAIN_EMBEDDINGS_MODEL": "stand-in",
            "BRAIN_EMBEDDINGS_MODEL_VERSION": "1",
            "BRAIN_EMBEDDINGS_DIMENSION": str(DIMENSION),
            "BRAIN_LOG_LEVEL": "INFO",
        }
        arguments = ("tests.worker.measure_rebuild_memory", "child", kind, str(synced))
        with started(url, directory, *arguments, **environment) as worker:
            await asyncio.to_thread(worker.wait_for_text, "worker_started")
            pid = worker.process.pid
            await asyncio.sleep(5)
            print(f"idle: {memory(pid, 'VmRSS'):.0f} MiB", flush=True)
            load, begun = os.getloadavg(), time.monotonic()
            number = await site.ask({**REBUILD, "grace_seconds": 5})
            while (await site.get(number)).state != "running":
                await asyncio.sleep(0.2)
            async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
                source = await sources.upsert(conn, name=kind, connector_type=kind)
            job = await enqueue(url, "sync", kind, {"source_id": str(source.id)})
            sync_ended = 0.0
            while (request := await site.get(number)).state not in ("done", "failed"):
                if not sync_ended and await state_of(url, job) == "succeeded":
                    sync_ended = time.monotonic() - begun
                await asyncio.sleep(0.5)
            took = time.monotonic() - begun
            peak = memory(pid, "VmHWM")
            made = request.result and report(request)
            print(f"rebuild: {request.state} after {took:.0f} s, {made}")
            during = f"during the rebuild, after {sync_ended:.0f} s" if sync_ended else "too late"
            print(f"sync of {synced} items: {await state_of(url, job)}, {during}")
            print(f"peak of the worker's process: {peak:.0f} MiB; load {load} to {os.getloadavg()}")
            worker.process.send_signal(signal.SIGTERM)
            await asyncio.to_thread(worker.wait)
    await world.drop_indexes()


def parent(items: int, synced: int) -> int:
    with (
        temporary_database(services.require(services.DATABASE_URL)) as url,
        tempfile.TemporaryDirectory() as directory,
    ):
        asyncio.run(measured(url, Path(directory), items, synced))
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["child"]:
        sys.exit(child(sys.argv[2], int(sys.argv[3])))
    items, synced = [int(value) for value in sys.argv[1:]] or (5000, 1000)
    sys.exit(parent(items, synced))
