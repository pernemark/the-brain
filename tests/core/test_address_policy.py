"""The address table and the allow-list matching (M04-1 criteria 4 and 5; pure, no I/O)."""

from __future__ import annotations

import random
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network
from uuid import UUID

import pytest

from brain.core import address_policy
from brain.core.address_policy import (
    AllowEntry,
    addresses_allowed,
    classify,
    network_has_forbidden,
    unwrap,
)

SOURCE = UUID("00000000-0000-4000-8000-00000000000a")

# The table of ``docs/work/M04-1.md`` criterion 4, written out here independently of the module,
# so dropping an entry from the module turns the test red.
SPEC_FORBIDDEN = (
    "0.0.0.0/8",
    "169.254.0.0/16",
    "224.0.0.0/4",
    "240.0.0.0/4",
    "100.100.100.200/32",
    "192.0.0.192/32",
    "168.63.129.16/32",
    "::/128",
    "fe80::/10",
    "ff00::/8",
    "fd00:ec2::254/128",
)
SPEC_INTERNAL = (
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.88.99.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "::1/128",
    "100::/64",
    "2001::/23",
    "2001:db8::/32",
    "2002::/16",
    "3fff::/20",
    "5f00::/16",
    "fc00::/7",
    "fec0::/10",
)
SPEC_EMBEDDED = ("::ffff:0:0/96", "::ffff:0:0:0/96", "::/96", "64:ff9b::/96", "64:ff9b:1::/48")
FORBIDDEN_NETS = [ip_network(n) for n in SPEC_FORBIDDEN]
INTERNAL_NETS = [ip_network(n) for n in SPEC_INTERNAL]
EMBEDDING = [IPv6Network(n) for n in SPEC_EMBEDDED]
TABLE = [(net, "forbidden") for net in FORBIDDEN_NETS] + [
    (net, "internal") for net in INTERNAL_NETS
]


def _within(net: IPv4Network | IPv6Network) -> list[IPv4Address | IPv6Address]:
    first, last = net.network_address, net.broadcast_address
    middle = ip_address(int(first) + (int(last) - int(first)) // 2)
    return [first, middle, last]


def _expected(address: IPv4Address | IPv6Address) -> str:
    """The class by the spec's table above, written independently of the module."""
    checked: IPv4Address | IPv6Address = address
    if isinstance(address, IPv6Address) and address not in (IPv6Address("::"), IPv6Address("::1")):
        for prefix in EMBEDDING:
            if address in prefix:
                checked = IPv4Address(int(address) & 0xFFFFFFFF)
    same = [net for net in FORBIDDEN_NETS if net.version == checked.version]
    if any(checked in net for net in same):
        return "forbidden"
    same = [net for net in INTERNAL_NETS if net.version == checked.version]
    if any(checked in net for net in same):
        return "internal"
    if checked.version == 6 and checked not in IPv6Network("2000::/3"):
        return "internal"
    return "public"


def _cases() -> list[tuple[str, str]]:
    cases: list[tuple[str, str]] = []
    for net, kind in TABLE:
        for address in _within(net):
            # A forbidden single address inside an internal block keeps forbidden (it wins).
            cases.append((str(address), _expected(address)))
            assert _expected(address) in (kind, "forbidden")
        for outside in (int(net.network_address) - 1, int(net.broadcast_address) + 1):
            limit = 2**32 if net.version == 4 else 2**128
            if 0 <= outside < limit:
                neighbour = ip_address(outside) if net.version == 6 else IPv4Address(outside)
                cases.append((str(neighbour), _expected(neighbour)))
    embedded = {
        "127.0.0.1": "internal",
        "10.0.0.1": "internal",
        "169.254.169.254": "forbidden",
        "100.128.0.1": "public",
    }
    for v4, kind in embedded.items():
        low = int(IPv4Address(v4))
        cases.append((v4, kind))
        for prefix in EMBEDDING:
            cases.append((str(IPv6Address(int(prefix.network_address) | low)), kind))
    return cases


@pytest.mark.parametrize(("address", "kind"), _cases())
def test_classify_table(address: str, kind: str) -> None:
    assert classify(ip_address(address)) == kind


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        ("0.0.0.0", "forbidden"),
        ("169.254.169.254", "forbidden"),
        ("169.254.170.2", "forbidden"),
        ("255.255.255.255", "forbidden"),
        ("192.0.0.192", "forbidden"),
        ("192.0.0.193", "internal"),
        ("100.100.100.200", "forbidden"),
        ("168.63.129.16", "forbidden"),
        ("fd00:ec2::254", "forbidden"),
        ("fd00:ec2::253", "internal"),
        ("::", "forbidden"),
        ("::1", "internal"),
        ("::2", "forbidden"),  # IPv4-compatible 0.0.0.2
        ("::ffff:169.254.169.254", "forbidden"),
        ("64:ff9b:1:ffff::a9fe:a9fe", "forbidden"),
        ("64:ff9b::127.0.0.1", "internal"),
        ("2001:db8::1", "internal"),
        ("2002:a9fe:a9fe::1", "internal"),
        ("4000::1", "internal"),  # outside 2000::/3
        ("2600:db8::1", "public"),
        ("8.8.4.0", "public"),
        ("100.64.0.0", "internal"),
        ("100.127.255.255", "internal"),
        ("100.128.0.0", "public"),
    ],
)
def test_classify_named_addresses(address: str, kind: str) -> None:
    assert classify(ip_address(address)) == kind


def test_unwrap_every_embedded_form() -> None:
    target = IPv4Address("10.1.2.3")
    for prefix in EMBEDDING:
        assert unwrap(IPv6Address(int(prefix.network_address) | int(target))) == target
    assert unwrap(IPv6Address("::")) == IPv6Address("::")
    assert unwrap(IPv6Address("::1")) == IPv6Address("::1")


def test_forbidden_beats_allow_list() -> None:
    everything = AllowEntry(
        frozenset({SOURCE}),
        "meta.test",
        frozenset({80}),
        (ip_network("169.254.0.0/16"), ip_network("0.0.0.0/0"), ip_network("::/0")),
    )
    for value in ("169.254.169.254", "::ffff:169.254.169.254", "0.0.0.0", "fe80::1", "ff02::1"):
        address = ip_address(value)
        assert everything.holds(address)  # matched by the entry's networks...
        assert not addresses_allowed((everything,), SOURCE, "meta.test", 80, (address,))
    assert addresses_allowed((everything,), SOURCE, "meta.test", 80, (ip_address("10.0.0.1"),))


def test_scope_identifier_refused() -> None:
    entry = AllowEntry(frozenset({SOURCE}), "h.test", frozenset({80}), (ip_network("::/0"),))
    assert not addresses_allowed((entry,), SOURCE, "h.test", 80, (IPv6Address("fd00::1%eth0"),))
    assert not addresses_allowed((entry,), SOURCE, "h.test", 80, ())


@pytest.mark.parametrize(
    ("network", "forbidden"),
    [
        ("0.0.0.0/0", True),
        ("::/0", True),
        ("169.254.0.0/16", True),
        ("169.254.169.254/32", True),
        ("168.63.0.0/16", True),
        ("10.0.0.0/8", False),
        ("127.0.0.0/8", False),
        ("192.0.0.0/24", True),  # holds 192.0.0.192
        ("192.0.0.0/25", False),
        ("::ffff:0:0/96", True),
        ("::ffff:169.254.0.0/112", True),
        ("::ffff:10.0.0.0/104", False),
        ("64:ff9b:1::/48", True),
        ("64:ff9b::/64", True),
        ("fd00::/8", True),  # holds fd00:ec2::254
        ("fd01::/16", False),
        ("2001:db8::/32", False),
        ("fe80::/64", True),
        ("::1/128", False),
        ("::/127", True),
        ("::/126", True),
    ],
)
def test_network_has_forbidden(network: str, forbidden: bool) -> None:
    assert network_has_forbidden(ip_network(network)) is forbidden


def test_entry_networks_compare_versions() -> None:
    entry = AllowEntry(frozenset({SOURCE}), "h.test", frozenset({80}), (ip_network("::/96"),))
    # ``ipaddress`` would answer 10.0.0.1 in ::/96 by bits alone; the entry does not.
    assert not entry.holds(IPv4Address("10.0.0.1"))


# Differences from the standard library, documented: where it answers ``is_global`` True we may
# still say internal, and where it says private, reserved and the rest we may still say public.
NOT_PUBLIC_THOUGH_GLOBAL: list[IPv4Network | IPv6Network] = [
    IPv4Network("192.0.0.9/32"),  # stdlib: global (Port Control Protocol anycast); here internal
    IPv4Network("192.0.0.10/32"),  # stdlib: global (TURN anycast); here internal
    IPv4Network("192.88.99.0/24"),  # stdlib: global (6to4 relay); here internal
    IPv4Network("168.63.129.16/32"),  # a cloud platform address: forbidden here
    IPv4Network("100.100.100.200/32"),  # inside 100.64.0.0/10 anyway; forbidden here
    IPv6Network("2001::/23"),  # stdlib: some sub-blocks global; here internal as a whole
    IPv6Network("2002::/16"),  # 6to4: here internal
    IPv6Network("3fff::/20"),
    IPv6Network("5f00::/16"),
    IPv6Network("64:ff9b::/96"),  # embedded IPv4: classified as the IPv4 address
    IPv6Network("64:ff9b:1::/48"),
    IPv4Network("224.0.0.0/4"),  # stdlib: multicast is "global" for some; forbidden here
    IPv6Network("ff00::/8"),
    IPv6Network("fd00:ec2::254/128"),
]
# Every IPv6 address outside Global Unicast 2000::/3 that no entry names: internal here, while the
# standard library calls the unassigned space global.
GLOBAL_UNICAST = IPv6Network("2000::/3")
PUBLIC_THOUGH_NOT_GLOBAL: list[IPv4Network] = [
    IPv4Network("100.64.0.0/10"),  # never public here either; listed for stdlib versions
]


def _sample(rng: random.Random) -> IPv4Address | IPv6Address:
    pick = rng.random()
    if pick < 0.45:
        return IPv4Address(rng.getrandbits(32))
    if pick < 0.6:
        net, _ = rng.choice(TABLE)
        span = int(net.broadcast_address) - int(net.network_address)
        return ip_address(int(net.network_address) + rng.randint(0, span))
    if pick < 0.75:
        prefix = rng.choice(EMBEDDING)
        return IPv6Address(int(prefix.network_address) | rng.getrandbits(32))
    if pick < 0.85:
        return IPv6Address((0x2000 + rng.getrandbits(13)) << 112 | rng.getrandbits(112))
    return IPv6Address(rng.getrandbits(128))


@pytest.mark.parametrize("seed", range(8))
def test_agrees_with_ipaddress_where_both_decide(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(4000):
        address = _sample(rng)
        ours = classify(address)
        checked = unwrap(address)
        if ours == "public":
            assert not any(
                checked.version == net.version and checked in net
                for net in PUBLIC_THOUGH_NOT_GLOBAL
            )
            for flag in ("private", "loopback", "link_local", "multicast", "reserved"):
                assert not getattr(checked, f"is_{flag}"), (seed, str(address), flag)
            assert not checked.is_unspecified, (seed, str(address))
        if checked.is_loopback or checked.is_link_local or checked.is_multicast:
            assert ours != "public", (seed, str(address))
        if checked.is_unspecified or (checked.version == 4 and checked.is_link_local):
            assert ours == "forbidden", (seed, str(address))
        if ours != "public" and checked.is_global:
            documented = any(
                checked.version == net.version and checked in net
                for net in NOT_PUBLIC_THOUGH_GLOBAL
            )
            documented = documented or address != checked  # embedded forms
            documented = documented or (checked.version == 6 and checked not in GLOBAL_UNICAST)
            assert documented, (seed, str(address))


def test_module_is_data_with_registry_comments() -> None:
    source = address_policy.__file__
    with open(source, encoding="utf-8") as handle:
        lines = [line for line in handle if line.strip().startswith(("_V4(", "_V6("))]
    assert lines
    assert all("#" in line for line in lines)


def test_module_tables_are_the_spec_tables() -> None:
    """Each table row is named even when a broader rule covers it (``::1`` and ``fc00::/7`` are
    outside 2000::/3 and internal anyway): the tables are the documented list, row for row."""
    module_forbidden = address_policy.FORBIDDEN_V4 + address_policy.FORBIDDEN_V6
    module_internal = address_policy.INTERNAL_V4 + address_policy.INTERNAL_V6
    assert list(module_forbidden) == FORBIDDEN_NETS
    assert list(module_internal) == INTERNAL_NETS
    assert list(address_policy.EMBEDDED_V4) == EMBEDDING


@pytest.mark.parametrize("bad", ["169.254.169.254", "0.0.0.0", "fe80::1", "ff02::1"])
@pytest.mark.parametrize("position", [1, 2])
def test_every_answer_is_checked_not_only_the_first(bad: str, position: int) -> None:
    """A forbidden answer after public ones is refused even by an entry whose networks would
    hold it (an entry built directly: the settings refuse such networks)."""
    wide = AllowEntry(
        frozenset({SOURCE}),
        "mixed.test",
        frozenset({443}),
        (ip_network("0.0.0.0/0"), ip_network("::/0")),
    )
    answers = [ip_address("100.128.0.1"), ip_address("2600:db8::1")]
    answers.insert(position, ip_address(bad))
    assert not addresses_allowed((wide,), SOURCE, "mixed.test", 443, tuple(answers))
    assert addresses_allowed((wide,), SOURCE, "mixed.test", 443, tuple(answers[:1]))


def test_a_scope_identifier_on_a_later_answer_is_refused() -> None:
    answers = (ip_address("2600:db8::1"), IPv6Address("2600:db8::2%eth0"))
    assert not addresses_allowed((), SOURCE, "scoped.test", 443, answers)


def test_entry_matches_its_sources_host_and_port_exactly() -> None:
    other = UUID("00000000-0000-4000-8000-00000000000b")
    item = AllowEntry(
        frozenset({SOURCE}), "wiki.test", frozenset({8443}), (ip_network("10.0.0.0/8"),)
    )
    assert item.matches(SOURCE, "wiki.test", 8443)
    assert not item.matches(other, "wiki.test", 8443)
    assert not item.matches(SOURCE, "wiki2.test", 8443)
    assert not item.matches(SOURCE, "wiki.test", 443)
    assert address_policy.entries_for((item,), other, "wiki.test", 8443) == ()
    assert not address_policy.port_allowed((item,), frozenset({443}), other, "wiki.test", 8443)
    internal = (ip_address("10.1.2.3"),)
    assert addresses_allowed((item,), SOURCE, "wiki.test", 8443, internal)
    assert not addresses_allowed((item,), other, "wiki.test", 8443, internal)
