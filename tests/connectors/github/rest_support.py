"""Helpers of the M05-2 REST client tests: the replay fetcher, a synthetic token and fakes.

Synthetic data only: the hosts are ``api.github.com`` (replayed, never reached) and
``ghes.example.test``; logins are ``synthetic-user-N``; the token is made up. Nothing here opens a
socket: the fetch layer runs for real over :class:`ReplayTransport`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.connectors.github import GitHubClient
from brain.connectors.github.rest_auth import CredentialProvider
from brain.core.connector_api import (
    Credential,
    FetchFailed,
    Secret,
    SecretReader,
    Source,
    SourceLimits,
)
from brain.core.fetch_adapters import Hop
from brain.core.fetch_client import Fetcher
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import (
    Exchange,
    Replayed,
    ReplayTransport,
    load_exchanges,
    replay_fetcher,
)

FIXTURES = Path(__file__).parent / "fixtures" / "rest"
API = "https://api.github.com"
GHES = "https://ghes.example.test/api/v3"
TOKEN = "synthetic-github-token-0001"
CANARY = "LEAK-CANARY-GITHUB-TOKEN"
SECRET_NAME = "github_token"
JSON = (("Content-Type", "application/json; charset=utf-8"),)
NOW = 1_800_000_000.0


def fixture(name: str) -> list[Exchange]:
    return load_exchanges(FIXTURES / name)


def body(value: Any) -> bytes:
    return json.dumps(value).encode("utf-8")


def ok(
    url: str, value: Any = None, headers: tuple[tuple[str, str], ...] = (), times: int = 1
) -> Exchange:
    data = body({"id": 1} if value is None else value)
    return Exchange("GET", url, 200, JSON + headers, data, times=times)


def answer(
    url: str,
    status: int,
    headers: tuple[tuple[str, str], ...] = (),
    data: bytes = b"",
    times: int = 1,
) -> Exchange:
    return Exchange("GET", url, status, headers, data, times=times)


class FlakyTransport(ReplayTransport):
    """A replay transport that raises the given ``FetchFailed`` reasons first, one per send."""

    def __init__(self, exchanges: list[Exchange], failures: list[str]) -> None:
        super().__init__(exchanges)
        self.failures = list(failures)
        self.failed = 0

    async def send(self, hop: Hop) -> Replayed:
        if self.failures:
            self.failed += 1
            raise FetchFailed(self.failures.pop(0))
        return await super().send(hop)


@dataclass
class Clock:
    now: float = NOW
    sleeps: list[float] = field(default_factory=list)

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass
class Reads:
    """A secret reader over one synthetic token that counts reads."""

    token: str | None = TOKEN
    count: int = 0

    def read(self, name: str) -> str:
        self.count += 1
        if self.token is None or name != SECRET_NAME:
            raise KeyError("no such synthetic secret")
        return self.token

    def reader(self) -> SecretReader:
        return SecretReader(self.read)


class CountingProvider:
    """A provider double: counts calls and gives the token as a credential for ``origin``."""

    def __init__(self, origin: str = API, token: str = TOKEN) -> None:
        self.origin = origin
        self.token = token
        self.calls = 0

    async def credential(self) -> Credential:
        self.calls += 1
        return Credential.bearer(self.origin, Secret(self.token))

    def __repr__(self) -> str:
        return "<CountingProvider>"


@dataclass
class Rig:
    transport: ReplayTransport
    source: Source
    client: GitHubClient
    clock: Clock
    reads: Reads


def rig(
    exchanges: list[Exchange] | ReplayTransport,
    *,
    api_url: str = API,
    reads: Reads | None = None,
    provider: CredentialProvider | None = None,
    max_item_bytes: int | None = None,
    **settings: Any,
) -> Rig:
    transport = exchanges if isinstance(exchanges, ReplayTransport) else ReplayTransport(exchanges)
    source_id = uuid4()
    fetcher: Fetcher = replay_fetcher(transport, source_id=source_id, **settings)
    reads = reads or Reads()
    source = make_source(
        "github",
        {"api_url": api_url, "token_ref": SECRET_NAME},
        reads.reader(),
        fetcher,
        source_id=source_id,
    )
    if max_item_bytes is not None:
        source = Source(
            source.id,
            source.connector_type,
            dict(source.config),
            reads.reader(),
            SourceLimits(max_item_bytes),
            fetcher,
        )
    clock = Clock()
    client = GitHubClient(source, provider=provider, clock=clock, sleep=clock.sleep)
    return Rig(transport, source, client, clock, reads)


@dataclass
class Recorded:
    calls: list[dict[str, Any]] = field(default_factory=list)


@contextmanager
def recording_fetcher(monkeypatch: pytest.MonkeyPatch) -> Iterator[Recorded]:
    """Records the keyword arguments of every ``Fetcher.request`` call (the client's view)."""
    recorded = Recorded()
    original = Fetcher.request

    async def request(self: Fetcher, method: str, url: str, **kwargs: Any) -> Any:
        recorded.calls.append({"method": method, "url": url, **kwargs})
        return await original(self, method, url, **kwargs)

    monkeypatch.setattr(Fetcher, "request", request)
    yield recorded
