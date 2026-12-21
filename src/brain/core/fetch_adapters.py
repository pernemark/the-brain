"""The fetch layer's two adapters and what passes between them (``docs/work/M04-1.md`` 7, 14).

A :class:`Resolver` turns a name into addresses, once per hop. A :class:`Transport` sends one
:class:`Hop`: the checked URL parts, the addresses the layer checked for it, the headers it may
carry and the credential it may write. The real ones are ``brain.core.fetch_transport`` and
``brain.core.fetch_resolver``; the fakes are in ``brain.testing.fake_fetch``. Every transport
calls :func:`check_hop` before it opens anything, so a hop whose target the policy refuses never
reaches a socket, even if the layer above were wrong.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address
from typing import Protocol

from brain.core import address_policy
from brain.core.connector_errors import FetchRefused
from brain.core.fetch_policy import Url
from brain.core.fetch_settings import FetchPolicy
from brain.core.fetch_values import Credential

Address = IPv4Address | IPv6Address
Headers = tuple[tuple[str, str], ...]


@dataclass(frozen=True, repr=False)
class Hop:
    """One request the transport sends: to ``url`` (parts, never a string), connecting only to
    ``addresses`` in order, with ``headers`` (the layer's and, on the first origin, the
    connector's), the ``credential`` to write as ``Authorization`` (only when its origin is the
    hop's) and the ``body`` (``POST`` only)."""

    method: str
    url: Url
    addresses: tuple[Address, ...]
    headers: Headers
    credential: Credential | None
    body: bytes
    policy: FetchPolicy

    def __repr__(self) -> str:
        return f"<Hop {self.method}>"


class HopResponse(Protocol):
    """A response whose status line and header block were read; the body not yet."""

    @property
    def status(self) -> int: ...

    @property
    def headers(self) -> Headers: ...

    def chunks(self) -> AsyncGenerator[bytes, None]:
        """The body as received (still content-coded), in chunks."""
        ...

    async def aclose(self) -> None: ...


class Resolver(Protocol):
    async def resolve(self, host: str, port: int) -> tuple[Address, ...]: ...


class Transport(Protocol):
    async def send(self, hop: Hop) -> HopResponse: ...


def check_hop(hop: Hop) -> None:
    """The transport's own check before it opens anything: the port and every address are
    allowed for the hop's source and host, and a credential is only for the hop's origin (over
    ``http`` only with the allow-list flag). :class:`FetchRefused` otherwise."""
    policy = hop.policy
    url = hop.url
    source = policy.source_id
    if not policy.network or source is None:
        raise FetchRefused("no_network")
    if not address_policy.port_allowed(policy.entries, policy.ports, source, url.host, url.port):
        raise FetchRefused("port")
    if not address_policy.addresses_allowed(
        policy.entries, source, url.host, url.port, hop.addresses
    ):
        raise FetchRefused("address")
    credential = hop.credential
    if credential is not None:
        if credential.origin_url.origin != url.origin:
            raise FetchRefused("credential")
        if url.scheme == "http" and not policy.plain_http_credentials(url.host, url.port):
            raise FetchRefused("credential")
