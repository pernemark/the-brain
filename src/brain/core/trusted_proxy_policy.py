"""Which networks an operator may trust as proxies, pure: no I/O (M12-10 decision 3, code rule 3).

``BRAIN_API_TRUSTED_PROXIES`` entries are checked here, so that ``brain.config`` can validate them
without importing ``brain.api`` (ADR 0003 layering). An entry is a strict CIDR network: no name, no
zone id, no host bits. A network wider than /8 (IPv4), /32 (IPv6) or /104 (IPv4-mapped IPv6) is
refused, because it would trust nearly every peer and let any client choose its own key through
``X-Forwarded-For`` (``brain.api.client_key_calc``). Imports nothing from ``brain``.
"""

from __future__ import annotations

from ipaddress import IPv4Network, IPv6Network, ip_network
from typing import Final

Network = IPv4Network | IPv6Network

# The widest network an operator may trust: anything wider trusts nearly every peer.
MIN_IPV4_PREFIX: Final = 8
MIN_IPV6_PREFIX: Final = 32
MIN_MAPPED_PREFIX: Final = 104
MAPPED: Final = IPv6Network("::ffff:0:0/96")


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
    elif network.subnet_of(MAPPED):
        wide = network.prefixlen < MIN_MAPPED_PREFIX
    else:
        wide = network.prefixlen < MIN_IPV6_PREFIX
    if wide:
        raise ValueError("a trusted proxy network is too wide")
    return network
