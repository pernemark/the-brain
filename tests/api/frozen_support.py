"""The read API on its own pool behind a proxy that freezes the path (M12-56). Synthetic data only.

:func:`frozen_app` is ``create_app`` with a pool of its own to the database of ``url``, through a
``brain.testing.freezing_proxy``, and a content store that can be made never to answer. A test
chooses the moment of the freeze by events; only the hold bound itself is time.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI

from brain.api.app import create_app
from brain.api.request_metrics import RequestMetrics
from brain.api.run_identity import RunContext, run_context
from brain.core.content_store import ContentStore
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from brain.testing.freezing_proxy import FreezingProxy, freezing_proxy
from tests.api.item_support import READERS
from tests.api.read_support import CountingFactory, Reads, pool_settings
from tests.api.run_support import TEST_ROUTE, CountingAuthenticator

BOUND = 1.0
"""The hold bound of the frozen runs, the setting's lower bound."""
LIMIT = BOUND + 2 + 1.5
"""The bound, the two seconds that the ending may take, and the suite's slack."""

Running = Callable[
    [FastAPI, FakeAuthenticator, CountingAuthenticator], AbstractAsyncContextManager[object]
]


def _lifespan(
    app: FastAPI, fake: FakeAuthenticator, counting: CountingAuthenticator
) -> AbstractAsyncContextManager[object]:
    return app.router.lifespan_context(app)


class StuckStore:
    """``get`` of ``inner``; once :attr:`stuck` it never answers until :meth:`release`."""

    def __init__(self, inner: ContentStore) -> None:
        self.inner = inner
        self.stuck = False
        self.waiting = 0
        self.entered = asyncio.Event()
        self._released = asyncio.Event()

    async def get(self, key: str, /) -> bytes:
        if self.stuck:
            self.waiting += 1
            self.entered.set()
            await self._released.wait()
        return await self.inner.get(key)

    def release(self) -> None:
        self.stuck = False
        self._released.set()


@dataclass
class Frozen:
    proxy: FreezingProxy
    reads: Reads
    factory: CountingFactory  # around the app's own pool
    store: StuckStore
    metrics: RequestMetrics
    served: object = None  # what ``running`` gave

    @property
    def token(self) -> str:
        return self.reads.token("user", "alice")

    async def get(self, path: str, **params: str) -> httpx.Response:
        return await self.reads.get(path, self.token, params=params)

    async def warm(self, path: str, **params: str) -> None:
        """A run on the open path, which has to answer: with time to spare on a slow machine,
        not under the hold bound that the frozen runs are about."""
        bound = self.reads.config.run_timeout
        self.reads.configure(run_timeout=30.0)
        response = await self.get(path, **params)
        assert response.status_code == 200, path
        self.reads.configure(run_timeout=bound)

    def timeouts(self) -> float:
        return sum(
            value
            for name, _, value in self.metrics.samples()
            if name == "brain_api_run_timeouts_total"
        )


async def timed(
    proxy: FreezingProxy, call: Awaitable[httpx.Response], limit: float = LIMIT
) -> tuple[int, float]:
    """The status of ``call`` and the seconds it took. A call that has not ended within ``limit``
    gets its path back, so that it ends and the time says how long it was held."""
    started = time.monotonic()
    task = asyncio.ensure_future(call)
    done, _ = await asyncio.wait({task}, timeout=limit)
    if not done:
        proxy.thaw()
    response = await task
    return response.status_code, round(time.monotonic() - started, 1)


@asynccontextmanager
async def frozen_app(
    url: str,
    secrets_dir: Path,
    store: ContentStore,
    *,
    running: Running = _lifespan,
    **settings: Any,
) -> AsyncIterator[Frozen]:
    """The app, started by ``running``, with one request answered so that its pool holds an open
    connection.
    ``GET /_test/run`` resolves a run context, as ``run_identity.resolve`` does."""
    async with freezing_proxy(url) as (proxy, proxied):
        fake = FakeAuthenticator()
        counting = CountingAuthenticator(fake)
        stuck = StuckStore(store)
        metrics = RequestMetrics()
        app = create_app(
            pool_settings(proxied, secrets_dir, api_run_timeout_seconds=BOUND, **settings),
            {},
            authenticator=counting,
            mapping_provider=FakeMappingProvider(direct={"alice": [READERS]}),
            store=stuck,
            metrics=metrics,
        )

        async def test_run(ctx: Annotated[RunContext, Depends(run_context)]) -> dict[str, str]:
            return {"kind": ctx.subject.kind}

        app.add_api_route(TEST_ROUTE, test_run, methods=["GET"])
        async with running(app, fake, counting) as served:
            reads = Reads(app, fake, counting)
            factory = CountingFactory(reads.config.connections)
            reads.configure(connections=factory)
            made = Frozen(proxy, reads, factory, stuck, metrics, served)
            await made.warm(TEST_ROUTE)
            try:
                yield made
            finally:
                stuck.release()
                proxy.thaw()
