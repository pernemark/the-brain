"""Stops for the tests of a ``put`` against the purge of the same blob (M12-29 criterion 3).

A :class:`Stop` counts the steps of one side and holds it at one of them, wherever that is: before
or after a statement or a commit, or in the thread that sends the object request.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import psycopg

from brain.core.content_store import ContentStore
from brain.core.s3_content_store import S3ContentStore
from brain.testing.fake_content_store import FakeContentStore
from tests.core.content_store_support import provider

WAIT_SECONDS = 30


class Stop:
    """Holds its side at step ``at`` (from 0) until :meth:`release`."""

    def __init__(self, at: int) -> None:
        self.at = at
        self.steps = 0
        self.reached = threading.Event()
        self._go = threading.Event()

    def block(self) -> None:
        """One step, in a thread."""
        here, self.steps = self.steps, self.steps + 1
        if here == self.at:
            self.reached.set()
            assert self._go.wait(WAIT_SECONDS), "nothing released the stop"

    async def step(self) -> None:
        await asyncio.to_thread(self.block)

    async def wait(self) -> None:
        assert await asyncio.to_thread(self.reached.wait, WAIT_SECONDS), "the step was not reached"

    def release(self) -> None:
        self._go.set()


class SteppedConnection:
    """A connection that counts a step before each statement, before each commit and after it."""

    def __init__(self, conn: psycopg.AsyncConnection[Any], stop: Stop) -> None:
        self._conn = conn
        self._stop = stop
        self.info = conn.info

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self._conn.transaction():
            yield
            await self._stop.step()
        await self._stop.step()

    async def execute(self, *args: Any) -> Any:
        await self._stop.step()
        return await self._conn.execute(*args)


def stepped_provider(url: str, stop: Stop) -> Any:
    """A ``ConnectionProvider`` like the service's: one transaction, committed at the end."""

    @asynccontextmanager
    async def connect() -> AsyncIterator[SteppedConnection]:
        async with provider(url)() as conn:
            stepped = SteppedConnection(conn, stop)
            async with stepped.transaction():
                yield stepped

    return connect


class _SteppedFake(FakeContentStore):
    def __init__(self, base: FakeContentStore, connect: Any, stop: Stop) -> None:
        super().__init__(connect)
        self._objects = base._objects  # one store, two callers
        self._stop = stop

    async def _write(self, key: str, data: bytes) -> None:
        await self._stop.step()
        await super()._write(key, data)
        await self._stop.step()

    async def _remove(self, key: str) -> None:
        await self._stop.step()
        await super()._remove(key)
        await self._stop.step()


class _SteppedClient:
    def __init__(self, client: Any, stop: Stop) -> None:
        self._client = client
        self._stop = stop

    def put_object(self, **kwargs: Any) -> Any:
        return self._stopped(self._client.put_object, kwargs)

    def delete_object(self, **kwargs: Any) -> Any:
        return self._stopped(self._client.delete_object, kwargs)

    def _stopped(self, call: Any, kwargs: dict[str, Any]) -> Any:
        self._stop.block()
        answer = call(**kwargs)
        self._stop.block()
        return answer


def stepped_store(base: ContentStore, settings: Any, connect: Any, stop: Stop) -> ContentStore:
    """A second store on the objects of ``base`` whose requests count a step before and after."""
    if isinstance(base, FakeContentStore):
        return _SteppedFake(base, connect, stop)
    store = S3ContentStore(settings, connect)
    store._client = _SteppedClient(store._client, stop)
    store._delete_client = _SteppedClient(store._delete_client, stop)
    return store
