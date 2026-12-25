"""A secrets volume that hangs, for the tests of M12-66. Synthetic names and values only.

:class:`Held` stands for the dead mount: what it holds does not answer until it is let go.
:class:`Asker` is a connector that asks for its credential in every call it can, and says which
address it had and what it got.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from brain.core import ingest, reconcile, secret_refs
from brain.core.catalog import sources
from brain.core.connector_api import (
    ChangeBatch,
    Checkpoint,
    EvidenceBatch,
    ItemRef,
    SecretUnavailable,
    Source,
)
from brain.core.source_secret_names_policy import source_secret_name
from tests.core.engine_support import Rig, make_job, make_rig
from tests.core.group_support import Grouped
from tests.core.secret_binding_support import bind_names, configure

REFUSED = "refused"
OLD_URL, NEW_URL = "https://old.invalid/api", "https://new.invalid/api"
OLD, NEW = "synthetic-old-value-5d10", "synthetic-new-value-c3e7"


class Held:
    """Holds what it wraps, from the call after the first ``free`` on, until :meth:`release`; with
    ``late`` after the real call, so that its answer is of before. ``threads`` made the calls."""

    def __init__(self, *, free: int = 0, late: bool = False) -> None:
        self.reached = threading.Event()
        self.threads: list[threading.Thread] = []
        self._free, self._late = free, late
        self._go = threading.Semaphore(0)
        self._open = False

    def _wait(self) -> None:
        self.threads.append(threading.current_thread())
        if len(self.threads) > self._free and not self._open:
            self.reached.set()
            self._go.acquire(timeout=20)  # bounded: on the event loop it would hold the test

    def wrap(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def held(*args: Any, **kwargs: Any) -> Any:
            if self._late:
                try:
                    return real(*args, **kwargs)
                finally:
                    self._wait()
            self._wait()
            return real(*args, **kwargs)

        return held

    def reads(self, monkeypatch: pytest.MonkeyPatch, *functions: str) -> Held:
        """Hold these read functions of ``secret_refs``."""
        for name in functions:
            monkeypatch.setattr(secret_refs, name, self.wrap(getattr(secret_refs, name)))
        return self

    def directory(self, monkeypatch: pytest.MonkeyPatch, directory: Path) -> Held:
        """Hold the first thing anybody does with ``directory``: to resolve it."""
        real = Path.resolve
        held = self.wrap(real)

        def resolve(path: Path, strict: bool = False) -> Path:
            found: Path = (held if path == directory else real)(path, strict)
            return found

        monkeypatch.setattr(Path, "resolve", resolve)
        return self

    async def arrived(self) -> None:
        async with asyncio.timeout(10):
            while not self.reached.is_set():
                await asyncio.sleep(0.005)

    def release_one(self) -> None:
        """Let go of the call that is held now, not of the next."""
        self._go.release()

    def release(self) -> None:
        self._open = True
        self._go.release(20)


@asynccontextmanager
async def loop_gaps() -> AsyncIterator[list[float]]:
    """The times the event loop took for one round, while the block ran. The garbage collector
    waits: its time grows with what the tests before this one left."""
    gaps: list[float] = []
    collects = gc.isenabled()
    gc.disable()
    loop = asyncio.get_running_loop()

    async def tick() -> None:
        while True:
            before = loop.time()
            await asyncio.sleep(0.01)
            gaps.append(loop.time() - before)

    task = asyncio.create_task(tick())
    await asyncio.sleep(0)
    try:
        yield gaps
    finally:
        await asyncio.sleep(0.02)  # the round that a held loop was in is counted
        task.cancel()
        if collects:
            gc.enable()


class Asker(Grouped):
    """``asked`` holds ``(call, address, value or refused)``. The hook ``ask`` runs before the first
    question of ``changes`` and ``discover``. With ``strict`` a refusal ends the call."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.asked: list[tuple[str, str, str]] = []
        self.keys: tuple[str, ...] = ("credential_ref",)
        self.strict = False

    def _ask(self, call: str, source: Source) -> None:
        for key in self.keys:
            if key not in source.config:
                continue
            try:
                got = source.secret(key).reveal()
            except SecretUnavailable:
                got = REFUSED
                if self.strict:
                    raise
            self.asked.append((call, source.config["base_url"], got))

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        await self._hook("ask")
        self._ask("changes", source)
        return await super().changes(source, checkpoint)

    async def discover(self, source: Source) -> Any:
        await self._hook("ask")
        self._ask("discover", source)
        return await super().discover(source)

    async def permissions_of(self, source: Source, refs: tuple[ItemRef, ...]) -> EvidenceBatch:
        self._ask("permissions_of", source)
        return await super().permissions_of(source, refs)


def asker(rig: Rig) -> Asker:
    assert isinstance(rig.connector, Asker)
    return rig.connector


@asynccontextmanager
async def asking_rig(url: str, base: Path, **settings: Any) -> AsyncIterator[Rig]:
    """A rig with both directories under ``base``, the file ``placed`` in the operator's, and two
    items."""
    (base / "secrets").mkdir(mode=0o700)
    (base / "entered").mkdir(mode=0o750)
    write(base / "secrets" / "placed", OLD)
    settings |= {"secrets_dir": base / "secrets", "source_secrets_dir": base / "entered"}
    async with make_rig(url, connector_cls=Asker, **settings) as rig:
        rig.add("one")
        rig.add("two", b"two")
        yield rig


def write(path: Path, value: str) -> None:
    path.write_text(value + "\n")


async def approved(
    rig: Rig, *names: str, url: str = OLD_URL, source_id: UUID | None = None
) -> None:
    """The source gets this address and these names, and the operator binds them."""
    keys = ("credential_ref", "other_ref")
    await configure(rig, {"base_url": url, **dict(zip(keys, names, strict=False))}, source_id)
    if names:
        await bind_names(rig, *names, source_id=source_id)


async def new_source(rig: Rig, place: str | None) -> UUID:
    """One more source of the rig; ``place`` is the directory its credential is in."""
    async with await psycopg.AsyncConnection.connect(rig.url, autocommit=True) as conn:
        made = await sources.upsert(conn, name=f"s-{uuid4()}", connector_type=rig.connector_type)
    if place == "entered":
        name = source_secret_name(made.id, "token")
        directory = rig.settings.source_secrets_dir
        assert directory is not None
        write(directory / name, OLD)
        await approved(rig, name, source_id=made.id)
    else:
        await approved(rig, *([] if place is None else ["placed"]), source_id=made.id)
    return made.id


HANDLERS = {"sync": ingest.sync, "reconcile": reconcile.reconcile}


async def run(rig: Rig, kind: str, source_id: UUID | None = None) -> None:
    await HANDLERS[kind](rig.env, make_job(kind, source_id or rig.source_id))
