"""The rate-limit key of a client, pure: no I/O (M12-10 decision 3, code rule 3).

- **Address.** The key is built from the socket peer address. An IPv4 address is used whole. An
  IPv6 address is cut to its /64 prefix, because one host can choose any address in its /64. An
  IPv4-mapped IPv6 address counts as its IPv4 address.
- **Trusted proxies.** Only when the peer is in one of the operator's trusted networks
  (``BRAIN_API_TRUSTED_PROXIES``, empty by default) is ``X-Forwarded-For`` read: the key is then
  the rightmost address in it that is not trusted. If the header is missing, holds anything that
  does not parse as a plain IP address (a name, an empty entry, a port, a zone id), or holds only
  trusted addresses, the key is the peer. The key never comes from a header when the peer is not
  trusted.
- **Length.** The values are joined with ``,`` first. When the joined text is longer than
  :data:`MAX_FORWARDED_CHARS` or holds more than :data:`MAX_FORWARDED_ENTRIES` entries, the whole
  header is ignored and the key is the peer. Nothing is ever cut and then parsed: a client could
  otherwise pad the header so that an address of its choosing sits at the cut.
- **No peer.** Without a peer address that parses (a Unix socket, a test transport), the key is
  the fixed :data:`UNKNOWN`, so every such client shares one pair of buckets, and one of them can
  exhaust it for all.
- **Contents.** A key is built from the parsed address, never from the header's text.

Not covered here: limits are per process, and an attacker holding many /64 prefixes is many
clients (``brain.api.rate_limiter``); that is the ingress's job.
"""

from __future__ import annotations

from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network
from typing import Final, NamedTuple

MAX_FORWARDED_CHARS: Final = 2048
MAX_FORWARDED_ENTRIES: Final = 32
UNKNOWN: Final = "unknown"
# The widest network an operator may trust: anything wider trusts nearly every peer.
MIN_IPV4_PREFIX: Final = 8
MIN_IPV6_PREFIX: Final = 32
MIN_MAPPED_PREFIX: Final = 104
_MAPPED: Final = IPv6Network("::ffff:0:0/96")
_BLANK: Final = " \t"

Address = IPv4Address | IPv6Address
Network = IPv4Network | IPv6Network


class ClientKey(NamedTuple):
    """A client's key and where it came from: ``peer``, ``forwarded`` or ``unknown``."""

    key: str
    bucket: str


UNKNOWN_CLIENT: Final = ClientKey(UNKNOWN, UNKNOWN)


def trusted_network(value: object) -> Network:
    """One ``BRAIN_API_TRUSTED_PROXIES`` entry: a strict CIDR network that is not too wide.

    Refuses a non-string, a name, a zone id, host bits set, an IPv4 network wider than /8, an IPv6
    network wider than /32 and an IPv4-mapped IPv6 network wider than /104. Fixed text."""
    if type(value) is not str or not value.isascii() or "%" in value:
        raise ValueError("a trusted proxy is not a CIDR network")
    try:
        network = ip_network(value, strict=True)
    except ValueError:
        raise ValueError("a trusted proxy is not a CIDR network") from None
    if isinstance(network, IPv4Network):
        wide = network.prefixlen < MIN_IPV4_PREFIX
    elif network.subnet_of(_MAPPED):
        wide = network.prefixlen < MIN_MAPPED_PREFIX
    else:
        wide = network.prefixlen < MIN_IPV6_PREFIX
    if wide:
        raise ValueError("a trusted proxy network is too wide")
    return network


def _parse(text: str) -> Address | None:
    if not text.isascii() or "%" in text:
        return None
    try:
        address = ip_address(text)
    except ValueError:
        return None
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _entry_address(entry: str) -> Address | None:
    """One ``X-Forwarded-For`` entry, without the blanks around it."""
    return _parse(entry.strip(_BLANK))


def _as_ipv4(network: Network) -> Network:
    if isinstance(network, IPv6Network) and network.subnet_of(_MAPPED):
        base = int(network.network_address) & 0xFFFFFFFF
        return IPv4Network((base, network.prefixlen - 96))
    return network


def _trusted(address: Address, trusted: tuple[Network, ...]) -> bool:
    return any(address in _as_ipv4(network) for network in trusted)


def _key(address: Address) -> str:
    if isinstance(address, IPv4Address):
        return str(address)
    return str(IPv6Network((address, 64), strict=False))


def _forwarded(forwarded: list[str], trusted: tuple[Network, ...]) -> Address | None:
    joined = ",".join(forwarded)
    if len(joined) > MAX_FORWARDED_CHARS:
        return None
    entries = joined.split(",")
    if len(entries) > MAX_FORWARDED_ENTRIES:
        return None
    addresses: list[Address] = []
    for entry in entries:
        address = _entry_address(entry)
        if address is None:
            return None
        addresses.append(address)
    for address in reversed(addresses):
        if not _trusted(address, trusted):
            return address
    return None


def client_key(peer: str | None, forwarded: list[str], trusted: tuple[Network, ...]) -> ClientKey:
    """The key of the client behind ``peer`` and the ``X-Forwarded-For`` values it sent."""
    address = None if peer is None else _parse(peer)
    if address is None:
        return UNKNOWN_CLIENT
    if forwarded and _trusted(address, trusted):
        origin = _forwarded(forwarded, trusted)
        if origin is not None:
            return ClientKey(_key(origin), "forwarded")
    return ClientKey(_key(address), "peer")
