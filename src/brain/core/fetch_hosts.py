"""The port and address checks of one hop, after one resolution (``docs/work/M04-1.md`` 5, 7).

For each hop the port must be allowed for the host (``fetch_ports`` or an allow-list entry for
this source and host), and the host's addresses are the IP literal itself or the answers of
exactly one call to the resolver, every one of which must pass ``address_policy`` for this
source, host and port. The transport then connects only to these addresses.
"""

from __future__ import annotations

import asyncio
from ipaddress import IPv4Address, IPv6Address

from brain.core import address_policy
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_adapters import Address, Resolver
from brain.core.fetch_policy import literal_of
from brain.core.fetch_settings import FetchPolicy
from brain.core.fetch_values import MAX_DNS_ADDRESSES


def check_port(policy: FetchPolicy, host: str, port: int) -> None:
    source = policy.source_id
    if source is None or not address_policy.port_allowed(
        policy.entries, policy.ports, source, host, port
    ):
        raise FetchRefused("port")


async def checked_addresses(
    policy: FetchPolicy, resolver: Resolver, host: str, port: int
) -> tuple[Address, ...]:
    """The literal, or one resolution's answers; every one allowed, else ``address``."""
    literal = literal_of(host)
    addresses = (literal,) if literal is not None else await resolve(policy, resolver, host, port)
    source = policy.source_id
    if source is None or not address_policy.addresses_allowed(
        policy.entries, source, host, port, addresses
    ):
        raise FetchRefused("address")
    return addresses


async def resolve(
    policy: FetchPolicy, resolver: Resolver, host: str, port: int
) -> tuple[Address, ...]:
    """One call to the resolver within ``dns_timeout``; any failure but the layer's own is
    ``dns``."""
    failed = False
    try:
        async with asyncio.timeout(policy.dns_timeout):
            answers = await resolver.resolve(host, port)
    except (FetchRefused, FetchFailed):
        raise
    except Exception:
        failed = True
    if failed:
        raise FetchFailed("dns")
    return check_answers(answers)


def check_answers(answers: object) -> tuple[Address, ...]:
    """A resolver's answers: exactly a non-empty tuple of addresses (else ``dns``), at most
    :data:`MAX_DNS_ADDRESSES` (else ``address``)."""
    if type(answers) is not tuple or not isinstance(answers, tuple) or not answers:
        raise FetchFailed("dns")
    if len(answers) > MAX_DNS_ADDRESSES:
        raise FetchRefused("address")
    checked: list[Address] = []
    for answer in answers:
        if type(answer) is not IPv4Address and type(answer) is not IPv6Address:
            raise FetchFailed("dns")
        checked.append(answer)
    return tuple(checked)
