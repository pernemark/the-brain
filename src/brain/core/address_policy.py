"""Which network addresses the fetch layer may reach (pure; no I/O; ``docs/work/M04-1.md`` 4, 5).

:func:`classify` answers ``public``, ``internal`` or ``forbidden`` for an IPv4 or IPv6 address,
from the tables below, never from the standard library's ``is_global`` and friends (whose answers
changed between Python 3.12 patch releases). An address that embeds an IPv4 address (mapped,
translated, compatible, NAT64) is classified, and matched against the allow-list, as that IPv4
address. ``forbidden`` wins over ``internal``, and both over ``public``.

A ``forbidden`` address is never reachable. An ``internal`` one is reachable only through an
operator allow-list entry (:class:`AllowEntry`) for this source, this host, this port and a network
holding the address. The allow-list lives only in the operator's settings (``brain.config``).
"""

from __future__ import annotations

from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_network
from typing import Literal
from uuid import UUID

Address = IPv4Address | IPv6Address
Network = IPv4Network | IPv6Network
Class = Literal["public", "internal", "forbidden"]

_V4 = IPv4Network
_V6 = IPv6Network

# IPv4 addresses never reachable, whatever the allow-list says.
FORBIDDEN_V4: tuple[IPv4Network, ...] = (
    _V4("0.0.0.0/8"),  # "This network" (RFC 791, RFC 1122)
    _V4("169.254.0.0/16"),  # Link-local (RFC 3927); holds the usual instance-metadata addresses
    _V4("224.0.0.0/4"),  # Multicast (RFC 5771)
    _V4("240.0.0.0/4"),  # Reserved (RFC 1112), with Limited broadcast 255.255.255.255 (RFC 919)
    _V4("100.100.100.200/32"),  # A well-known cloud instance-metadata address
    _V4("192.0.0.192/32"),  # A well-known cloud instance-metadata address
    _V4("168.63.129.16/32"),  # A well-known cloud platform (host agent) address
)
# IPv6 addresses never reachable, whatever the allow-list says.
FORBIDDEN_V6: tuple[IPv6Network, ...] = (
    _V6("::/128"),  # Unspecified address (RFC 4291)
    _V6("fe80::/10"),  # Link-local unicast (RFC 4291)
    _V6("ff00::/8"),  # Multicast (RFC 4291)
    _V6("fd00:ec2::254/128"),  # A well-known cloud instance-metadata address
)
# IPv4 addresses reachable only through an operator allow-list entry.
INTERNAL_V4: tuple[IPv4Network, ...] = (
    _V4("10.0.0.0/8"),  # Private-Use (RFC 1918)
    _V4("100.64.0.0/10"),  # Shared Address Space (RFC 6598)
    _V4("127.0.0.0/8"),  # Loopback (RFC 1122)
    _V4("172.16.0.0/12"),  # Private-Use (RFC 1918)
    _V4("192.0.0.0/24"),  # IETF Protocol Assignments (RFC 6890)
    _V4("192.0.2.0/24"),  # Documentation TEST-NET-1 (RFC 5737)
    _V4("192.88.99.0/24"),  # 6to4 Relay Anycast, deprecated (RFC 7526)
    _V4("192.168.0.0/16"),  # Private-Use (RFC 1918)
    _V4("198.18.0.0/15"),  # Benchmarking (RFC 2544)
    _V4("198.51.100.0/24"),  # Documentation TEST-NET-2 (RFC 5737)
    _V4("203.0.113.0/24"),  # Documentation TEST-NET-3 (RFC 5737)
)
# IPv6 addresses reachable only through an operator allow-list entry (besides everything outside
# 2000::/3 that no table names, see GLOBAL_UNICAST_V6).
INTERNAL_V6: tuple[IPv6Network, ...] = (
    _V6("::1/128"),  # Loopback address (RFC 4291)
    _V6("100::/64"),  # Discard-Only Address Block (RFC 6666)
    _V6("2001::/23"),  # IETF Protocol Assignments, Teredo included (RFC 2928, RFC 4380)
    _V6("2001:db8::/32"),  # Documentation (RFC 3849)
    _V6("2002::/16"),  # 6to4 (RFC 3056)
    _V6("3fff::/20"),  # Documentation (RFC 9637)
    _V6("5f00::/16"),  # Segment Routing SIDs (RFC 9602)
    _V6("fc00::/7"),  # Unique-Local (RFC 4193)
    _V6("fec0::/10"),  # Site-local, deprecated (RFC 3879)
)
# Global Unicast (RFC 4291): an IPv6 address outside it that no table names is internal.
GLOBAL_UNICAST_V6 = _V6("2000::/3")

# Prefixes that embed an IPv4 address in their last 32 bits.
EMBEDDED_V4: tuple[IPv6Network, ...] = (
    _V6("::ffff:0:0/96"),  # IPv4-mapped Address (RFC 4291)
    _V6("::ffff:0:0:0/96"),  # IPv4-translated Address (RFC 2765)
    _V6("::/96"),  # IPv4-compatible Address, deprecated (RFC 4291); not :: or ::1
    _V6("64:ff9b::/96"),  # IPv4-IPv6 Translation, well-known prefix (RFC 6052)
    _V6("64:ff9b:1::/48"),  # IPv4-IPv6 Translation, local-use prefix (RFC 8215)
)
_NOT_COMPATIBLE = (IPv6Address("::"), IPv6Address("::1"))
_LOOPBACK_V6 = _V6("::1/128")
_LOW_32 = 0xFFFFFFFF


def unwrap(address: Address) -> Address:
    """The IPv4 address ``address`` embeds, or ``address`` itself."""
    if type(address) is IPv6Address and address not in _NOT_COMPATIBLE:
        for prefix in EMBEDDED_V4:
            if address in prefix:
                return IPv4Address(int(address) & _LOW_32)
    return address


def classify(address: Address) -> Class:
    """``forbidden``, ``internal`` or ``public`` (after :func:`unwrap`)."""
    checked = unwrap(address)
    if type(checked) is IPv4Address:
        if any(checked in net for net in FORBIDDEN_V4):
            return "forbidden"
        if any(checked in net for net in INTERNAL_V4):
            return "internal"
        return "public"
    if any(checked in net for net in FORBIDDEN_V6):
        return "forbidden"
    if any(checked in net for net in INTERNAL_V6) or checked not in GLOBAL_UNICAST_V6:
        return "internal"
    return "public"


def network_has_forbidden(network: Network) -> bool:
    """True if any address of ``network`` is ``forbidden``, embedded forms included."""
    if type(network) is IPv4Network:
        return any(network.overlaps(net) for net in FORBIDDEN_V4)
    assert type(network) is IPv6Network  # for the type checker: one of the two
    if any(network.overlaps(net) for net in FORBIDDEN_V6):
        return True
    for prefix in EMBEDDED_V4:
        if not network.overlaps(prefix) or network == _LOOPBACK_V6:
            continue  # ::1 is the IPv6 loopback, never an IPv4-compatible address
        if network.prefixlen < 96:
            return True  # it holds every embedded IPv4 address of the prefix
        embedded = ip_network((int(network.network_address) & _LOW_32, network.prefixlen - 96))
        if network_has_forbidden(embedded):
            return True
    return False


@dataclass(frozen=True)
class AllowEntry:
    """One operator allow-list entry (``BRAIN_FETCH_ALLOW``), checked by ``brain.config``."""

    sources: frozenset[UUID]
    host: str
    ports: frozenset[int]
    networks: tuple[Network, ...]
    plain_http_credentials: bool = False

    def matches(self, source_id: UUID, host: str, port: int) -> bool:
        return source_id in self.sources and self.host == host and port in self.ports

    def holds(self, address: Address) -> bool:
        checked = unwrap(address)
        # The version first: ``ipaddress`` answers ``in`` across versions by bits alone.
        return any(checked.version == net.version and checked in net for net in self.networks)


def entries_for(
    entries: tuple[AllowEntry, ...], source_id: UUID, host: str, port: int
) -> tuple[AllowEntry, ...]:
    """The entries that list this source, this host (normal form) and this port."""
    return tuple(entry for entry in entries if entry.matches(source_id, host, port))


def port_allowed(
    entries: tuple[AllowEntry, ...], ports: frozenset[int], source_id: UUID, host: str, port: int
) -> bool:
    """``port`` is in the default ports, or an entry for this source and host lists it."""
    return port in ports or bool(entries_for(entries, source_id, host, port))


def addresses_allowed(
    entries: tuple[AllowEntry, ...],
    source_id: UUID,
    host: str,
    port: int,
    addresses: tuple[Address, ...],
) -> bool:
    """Every address may be reached: none ``forbidden``, none with a scope identifier, and every
    one that is not ``public`` held by one entry for this source, host and port."""
    if not addresses:
        return False
    for address in addresses:
        if type(address) is IPv6Address and address.scope_id is not None:
            return False
        if classify(address) == "forbidden":
            return False
    others = tuple(a for a in addresses if classify(a) != "public")
    if not others:
        return True
    return any(
        all(entry.holds(a) for a in others) for entry in entries_for(entries, source_id, host, port)
    )
