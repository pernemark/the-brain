"""Fakes of the fetch layer's adapters and the replay transport (``docs/work/M04-1.md`` 14, D7).

Synthetic data only; host names under ``.test`` (RFC 6761). The policy, redirects, credentials,
limits and text rules of ``brain.core.fetch_client`` run unchanged above these fakes.

- :class:`FakeResolver` answers names from a mapping (a tuple of address strings, or a callable
  given the number of earlier calls for that name, for rebinding tests) and records each call;
  an unknown name is ``FetchFailed("dns")``.
- :class:`ReplayTransport` serves recorded :class:`Exchange` s. It records every hop it is asked
  to send (``asked``, before its own check) and every hop it sends (``sent``: the target address
  and the headers, ``Authorization`` included), serves each exchange at most ``times``, raises
  :class:`UnexpectedRequest` for a request no exchange matches, and opens no socket.
- :func:`load_exchanges` reads a fixture file ``{"synthetic": true, "exchanges": [...]}``.
- :func:`replay_fetcher` builds a ``Fetcher`` with the real policy and these fakes.
"""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncGenerator, AsyncIterable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from brain.config import Settings
from brain.core.connector_errors import FetchFailed
from brain.core.fetch_adapters import Hop, check_hop
from brain.core.fetch_client import Fetcher
from brain.core.fetch_policy import parse_url
from brain.core.fetch_settings import for_source
from brain.core.fetch_values import authorization

# Just past the Shared Address Space (RFC 6598): ``public`` by the address table. No test ever
# connects to it (the replay transport opens no socket, and netguard would block one).
FAKE_PUBLIC_ADDRESS = "100.128.0.1"
CHUNK = 64 * 1024

Address = IPv4Address | IPv6Address
Answer = tuple[str, ...] | Callable[[int], tuple[str, ...]]
Body = bytes | Iterable[bytes] | AsyncIterable[bytes]
Pairs = tuple[tuple[str, str], ...]


class UnexpectedRequest(AssertionError):
    """No exchange matches a request (test-only text: it may name the URL)."""


class FakeResolver:
    def __init__(self, answers: Mapping[str, Answer]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, host: str, port: int) -> tuple[Address, ...]:
        earlier = sum(1 for name, _ in self.calls if name == host)
        self.calls.append((host, port))
        answer = self.answers.get(host)
        if answer is None:
            raise FetchFailed("dns")
        found = answer(earlier) if callable(answer) else answer
        return tuple(ip_address(value) for value in found)


@dataclass
class Exchange:
    """One recorded exchange: matched by ``method``, the normal-form ``url`` and the ``require``d
    request headers (name in any case, value exactly), served at most ``times``."""

    method: str
    url: str
    status: int = 200
    headers: Pairs = ()
    body: Body = b""
    require: Pairs = ()
    times: int = 1
    used: int = 0

    def matches(self, method: str, url: str, sent: Pairs) -> bool:
        if self.used >= self.times or method != self.method or url != self.url:
            return False
        given = {(name.lower(), value) for name, value in sent}
        return all((name.lower(), value) in given for name, value in self.require)


@dataclass(frozen=True)
class SentHop:
    method: str
    url: str
    address: Address
    headers: Pairs
    body: bytes

    def header(self, name: str) -> str | None:
        return next((v for k, v in self.headers if k.lower() == name.lower()), None)


@dataclass
class Replayed:
    status: int
    headers: Pairs
    body: Body
    closed: bool = False

    async def chunks(self) -> AsyncGenerator[bytes, None]:
        body = self.body
        if isinstance(body, bytes):
            for start in range(0, len(body), CHUNK):
                yield body[start : start + CHUNK]
        elif isinstance(body, AsyncIterable):
            async for chunk in body:
                yield chunk
        else:
            for chunk in body:
                yield chunk

    async def aclose(self) -> None:
        self.closed = True


@dataclass
class ReplayTransport:
    exchanges: list[Exchange]
    asked: list[Hop] = field(default_factory=list)
    sent: list[SentHop] = field(default_factory=list)
    unexpected: list[str] = field(default_factory=list)
    responses: list[Replayed] = field(default_factory=list)

    async def send(self, hop: Hop) -> Replayed:
        self.asked.append(hop)
        check_hop(hop)
        headers = list(hop.headers)
        if hop.credential is not None:
            headers.append(("Authorization", authorization(hop.credential)))
        url = hop.url.text
        self.sent.append(SentHop(hop.method, url, hop.addresses[0], tuple(headers), hop.body))
        for exchange in self.exchanges:
            if exchange.matches(hop.method, url, tuple(headers)):
                exchange.used += 1
                replayed = Replayed(exchange.status, exchange.headers, exchange.body)
                self.responses.append(replayed)
                return replayed
        self.unexpected.append(f"{hop.method} {url}")
        raise UnexpectedRequest(f"no exchange for {hop.method} {url}")

    def urls_asked(self) -> list[str]:
        return [hop.url.text for hop in self.asked]

    def assert_all_used(self) -> None:
        unused = [f"{e.method} {e.url}" for e in self.exchanges if e.used < e.times]
        if unused or self.unexpected:
            raise AssertionError(
                f"unused exchanges {unused}, unexpected requests {self.unexpected}"
            )


def _pairs(value: object) -> Pairs:
    if not isinstance(value, list):
        raise ValueError("headers must be a list of [name, value] pairs")
    return tuple((str(pair[0]), str(pair[1])) for pair in value)


def _exchange(item: Mapping[str, Any]) -> Exchange:
    if "body_base64" in item:
        body = base64.b64decode(item["body_base64"], validate=True)
    else:
        body = str(item.get("body", "")).encode("utf-8")
    return Exchange(
        method=str(item["method"]),
        url=parse_url(item["url"]).text,
        status=int(item.get("status", 200)),
        headers=_pairs(item.get("headers", [])),
        body=body,
        require=_pairs(item.get("require", [])),
        times=int(item.get("times", 1)),
    )


def load_exchanges(path: Path) -> list[Exchange]:
    """The exchanges of a fixture file labelled ``"synthetic": true`` or ``"source": "public"``
    (AGENTS.md); any other file is refused."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("a fetch fixture is a JSON object")
    if data.get("synthetic") is not True and data.get("source") != "public":
        raise ValueError('a fetch fixture must be labelled "synthetic": true or "source": "public"')
    return [_exchange(item) for item in data["exchanges"]]


def replay_fetcher(
    exchanges: list[Exchange] | ReplayTransport,
    *,
    source_id: UUID | None = None,
    allow: Iterable[Mapping[str, Any]] = (),
    answers: Mapping[str, Answer] | FakeResolver | None = None,
    **settings_overrides: Any,
) -> Fetcher:
    """A fetcher with the real policy for ``source_id`` (settings from ``settings_overrides``
    and the allow-list ``allow``), a :class:`FakeResolver` (by default every exchange's host
    answers :data:`FAKE_PUBLIC_ADDRESS`) and a :class:`ReplayTransport`."""
    transport = exchanges if isinstance(exchanges, ReplayTransport) else ReplayTransport(exchanges)
    if isinstance(answers, FakeResolver):
        resolver = answers
    else:
        default = {parse_url(e.url).host: (FAKE_PUBLIC_ADDRESS,) for e in transport.exchanges}
        resolver = FakeResolver(default | dict(answers or {}))
    settings = Settings.model_validate({"fetch_allow": list(allow), **settings_overrides})
    return Fetcher(for_source(settings, source_id or uuid4()), resolver, transport)
