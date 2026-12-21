"""Test harness for the rate limit, the authentication outcome and the request metrics (M12-10).

The app is ``create_app`` with the given settings, a fake authenticator, a counting connection
factory and a :class:`RequestMetrics` the test keeps; the installed limiter is rebuilt from the
same settings with a settable monotonic clock. Test-only routes, never part of ``create_app``:

- ``GET /_test/read``: ``read_in_run`` with ``Limited.read`` (by default it returns the run's kind).
- ``GET /_test/run``: the ``run_context`` dependency (``resolve``).

Synthetic data only.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any

import httpx
from fastapi import Depends, FastAPI, Request, Response

from brain.api.app import create_app
from brain.api.rate_limiter import RateLimiter
from brain.api.request_metrics import RequestMetrics
from brain.api.run_identity import RunContext, RunIdentityConfig, install, run_context
from brain.api.run_reads import RunSnapshot, read_in_run
from brain.config import Settings
from brain.core.identity import CallerAuthenticator
from brain.testing.fake_identity import FakeAuthenticator, FakeMappingProvider
from tests.api.read_support import CountingFactory
from tests.api.run_support import HOUR, REQUEST_ID, TEAM_A, CountingAuthenticator, connections_to

READ = "/_test/read"
RUN = "/_test/run"
TOO_MANY_BODY = b'{"detail":"rate_limited"}'


class Monotonic:
    """A settable monotonic clock for the limiter."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


async def _kind(run: RunSnapshot) -> dict[str, Any]:
    return {"kind": run.context.subject.kind}


@dataclass
class Limited:
    app: FastAPI
    fake: FakeAuthenticator
    authenticator: CountingAuthenticator
    connections: CountingFactory
    metrics: RequestMetrics
    clock: Monotonic
    read: Callable[[RunSnapshot], Awaitable[Any]] = _kind

    @property
    def config(self) -> RunIdentityConfig:
        config = self.app.state.run_identity
        assert type(config) is RunIdentityConfig
        return config

    @property
    def limiter(self) -> RateLimiter:
        limiter = self.config.limiter
        assert limiter is not None
        return limiter

    def configure(self, **changes: Any) -> None:
        install(self.app, dataclasses.replace(self.config, **changes))

    def user_token(self, identity: str = "alice") -> str:
        return self.fake.issue("user", identity, HOUR)

    def service_token(self, name: str) -> str:
        return self.fake.issue("service", name, HOUR)

    async def get(
        self,
        path: str = READ,
        token: str | None = None,
        *,
        headers: list[tuple[str, str]] | None = None,
        client: tuple[str, int] = ("198.51.100.7", 40000),
    ) -> httpx.Response:
        sent: list[tuple[str, str]] = [("X-Request-ID", REQUEST_ID)]
        if token is not None:
            sent.append(("Authorization", f"Bearer {token}"))
        sent.extend(headers or [])
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False, client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            return await http.get(path, headers=sent)

    def counted(self, name: str) -> dict[tuple[tuple[str, str], ...], float]:
        return {labels: value for found, labels, value in self.metrics.samples() if found == name}


def limited(
    url: str,
    settings: Settings | None = None,
    *,
    authenticator: CallerAuthenticator | None = None,
    clock: Monotonic | None = None,
    pooled: bool = False,
) -> Limited:
    """The harness over the database at ``url`` (a test fixture URL). ``pooled``: runs borrow from
    the app's own pool (``settings`` must name the database; open it with the app's lifespan)."""
    chosen = Settings() if settings is None else settings
    fake = FakeAuthenticator()
    counting = CountingAuthenticator(fake if authenticator is None else authenticator)
    direct = None if pooled else connections_to(url)
    metrics = RequestMetrics()
    mapping = FakeMappingProvider(members={"alice": ["team-a"]}, groups={"team-a": [TEAM_A]})
    app = create_app(
        chosen,
        {},
        authenticator=counting,
        mapping_provider=mapping,
        connections=direct,
        metrics=metrics,
    )
    installed = app.state.run_identity
    connections = CountingFactory(installed.connections)
    ticking = Monotonic() if clock is None else clock
    harness = Limited(app, fake, counting, connections, metrics, ticking)
    harness.configure(limiter=RateLimiter.from_settings(chosen, ticking), connections=connections)

    async def test_read(request: Request, response: Response) -> Any:
        return await read_in_run(request, response, harness.read)

    async def test_run(ctx: Annotated[RunContext, Depends(run_context)]) -> dict[str, str]:
        return {"kind": ctx.subject.kind}

    app.add_api_route(READ, test_read, methods=["GET"])
    app.add_api_route(RUN, test_run, methods=["GET"])
    return harness


def fields(record: logging.LogRecord) -> dict[str, Any]:
    """The structured ``fields`` of a log record (``extra={"fields": ...}``)."""
    found = record.__dict__["fields"]
    assert isinstance(found, dict)
    return found


def deep_strings(root: object, limit: int = 200_000) -> list[str]:
    """Every string reachable from ``root`` through attributes, slots, mappings and collections,
    with the ``repr`` of each object on the way, for canary checks."""
    found: list[str] = []
    seen: set[int] = set()
    pending: list[object] = [root]
    while pending and len(seen) < limit:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, (str, bytes)):
            found.append(item if isinstance(item, str) else item.decode("utf-8", "replace"))
            continue
        if isinstance(item, (int, float, type(None))):
            continue
        found.append(repr(item))
        if isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            pending.extend(item)
        if hasattr(item, "__dict__"):
            pending.append(vars(item))
        for slot in getattr(type(item), "__slots__", ()):
            if isinstance(slot, str) and hasattr(item, slot):
                pending.append(getattr(item, slot))
    return found
