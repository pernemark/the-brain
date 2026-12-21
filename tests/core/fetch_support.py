"""Helpers for the fetch layer's tests (M04-1). Synthetic data only: names under ``.test``.

:func:`rig` builds a fetcher for :data:`SOURCE` with the real policy, a ``FakeResolver`` and a
``ReplayTransport``, and returns all three so a test can see every hop that was asked for and sent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from brain.config import Settings
from brain.core.fetch_client import Fetcher
from brain.core.fetch_settings import for_source
from brain.testing.fake_fetch import (
    FAKE_PUBLIC_ADDRESS,
    Answer,
    Exchange,
    FakeResolver,
    ReplayTransport,
)

SOURCE = UUID("00000000-0000-4000-8000-00000000000a")
OTHER_SOURCE = UUID("00000000-0000-4000-8000-00000000000b")
PUBLIC = FAKE_PUBLIC_ADDRESS
PUBLIC_V6 = "2600:db8::1"  # outside every table entry: public (synthetic; never connected to)
SITE = "https://site.test"


@dataclass
class Rig:
    fetcher: Fetcher
    transport: ReplayTransport
    resolver: FakeResolver


def entry(
    host: str,
    ports: list[int],
    networks: list[str],
    *,
    sources: list[UUID] | None = None,
    plain_http_credentials: bool = False,
) -> dict[str, Any]:
    return {
        "sources": [str(s) for s in (sources or [SOURCE])],
        "host": host,
        "ports": ports,
        "networks": networks,
        "plain_http_credentials": plain_http_credentials,
    }


def settings(allow: list[dict[str, Any]] | None = None, **overrides: Any) -> Settings:
    return Settings.model_validate({"fetch_allow": allow or [], **overrides})


def rig(
    exchanges: list[Exchange],
    *,
    answers: Mapping[str, Answer] | None = None,
    allow: list[dict[str, Any]] | None = None,
    source: UUID = SOURCE,
    **overrides: Any,
) -> Rig:
    transport = ReplayTransport(exchanges)
    names = {"site.test": (PUBLIC,), "other.test": (PUBLIC,), "cdn.test": (PUBLIC,)}
    resolver = FakeResolver(names | dict(answers or {}))
    policy = for_source(settings(allow, **overrides), source)
    return Rig(Fetcher(policy, resolver, transport), transport, resolver)


def ok(url: str, body: bytes = b"hello", **kwargs: Any) -> Exchange:
    headers = kwargs.pop("headers", (("Content-Type", "text/plain"),))
    return Exchange("GET", url, 200, headers, body, **kwargs)


def redirect(url: str, location: str, status: int = 302, method: str = "GET") -> Exchange:
    return Exchange(method, url, status, (("Location", location),))
