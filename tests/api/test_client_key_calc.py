"""The rate-limit key of a client, pure (M12-10 criterion 4). Documentation addresses only
(RFC 5737 and RFC 3849) and synthetic names."""

from __future__ import annotations

from ipaddress import ip_network

import pytest

from brain.api import client_key_calc
from brain.api.client_key_calc import (
    MAX_FORWARDED_CHARS,
    MAX_FORWARDED_ENTRIES,
    UNKNOWN,
    client_key,
)
from brain.core.trusted_proxy_policy import Network

PROXY = "192.0.2.10"
TRUSTED: tuple[Network, ...] = (ip_network("192.0.2.0/24"), ip_network("2001:db8:ff::/48"))
CANARY = "canary-client.invalid"


def test_ipv4_peers_are_used_whole() -> None:
    assert client_key("198.51.100.7", [], ()) == ("198.51.100.7", "peer")
    assert client_key("198.51.100.8", [], ()).key != client_key("198.51.100.7", [], ()).key


def test_ipv6_peers_are_cut_to_their_64() -> None:
    one = client_key("2001:db8:1:2::1", [], ())
    two = client_key("2001:db8:1:2:ffff:ffff:ffff:ffff", [], ())
    other = client_key("2001:db8:1:3::1", [], ())
    assert one == two == ("2001:db8:1:2::/64", "peer")
    assert other.key != one.key


def test_an_ipv4_mapped_peer_is_its_ipv4_address() -> None:
    assert client_key("::ffff:198.51.100.7", [], ()) == client_key("198.51.100.7", [], ())


def test_a_peer_that_is_not_trusted_never_reads_the_header() -> None:
    assert client_key("198.51.100.7", ["203.0.113.9"], TRUSTED) == ("198.51.100.7", "peer")
    assert client_key("198.51.100.7", ["203.0.113.9"], ()) == ("198.51.100.7", "peer")


def test_a_trusted_peer_gives_the_rightmost_untrusted_address() -> None:
    assert client_key(PROXY, [f"203.0.113.9, {PROXY}"], TRUSTED) == ("203.0.113.9", "forwarded")
    sent = ["198.51.100.1, 203.0.113.9, 192.0.2.11"]
    assert client_key(PROXY, sent, TRUSTED) == ("203.0.113.9", "forwarded")
    v6 = client_key(PROXY, ["2001:db8:5::9"], TRUSTED)
    assert v6 == ("2001:db8:5::/64", "forwarded")
    mapped = client_key("::ffff:192.0.2.10", ["::ffff:203.0.113.9"], TRUSTED)
    assert mapped == ("203.0.113.9", "forwarded")


def test_a_mapped_trusted_network_matches_ipv4_peers() -> None:
    trusted = (ip_network("::ffff:192.0.2.0/120"),)
    assert client_key(PROXY, ["203.0.113.9"], trusted) == ("203.0.113.9", "forwarded")


@pytest.mark.parametrize(
    "header",
    [
        f"{CANARY}, {PROXY}",
        f"203.0.113.9,, {PROXY}",
        f", {PROXY}",
        "203.0.113.9:80",
        "[2001:db8::1]",
        "fe80::1%eth0",
        "203.0.113.9/32",
        "",
        " ",
        "\uff12\uff10\uff13.0.113.9",  # fullwidth digits
    ],
)
def test_a_header_with_anything_unparsable_gives_the_peer(header: str) -> None:
    key = client_key(PROXY, [header], TRUSTED)
    assert key == (PROXY, "peer")


def test_two_headers_are_joined() -> None:
    assert client_key(PROXY, ["203.0.113.9", "192.0.2.11"], TRUSTED) == ("203.0.113.9", "forwarded")


def test_only_trusted_entries_give_the_peer() -> None:
    assert client_key(PROXY, ["192.0.2.11, 192.0.2.12"], TRUSTED) == (PROXY, "peer")


@pytest.mark.parametrize("peer", [None, "testclient", "", "not an address"])
def test_no_peer_is_unknown(peer: str | None) -> None:
    assert client_key(peer, ["203.0.113.9"], TRUSTED) == (UNKNOWN, UNKNOWN)


def test_the_key_never_holds_the_header_text() -> None:
    headers = [[f"{CANARY}, {PROXY}"], [CANARY], [f"203.0.113.9 {CANARY}"]]
    for header in headers:
        key = client_key(PROXY, header, TRUSTED)
        assert CANARY not in key.key
        assert CANARY not in key.bucket


def _spaced(entries: list[str], total: int) -> str:
    """``entries`` joined with ``, ``, blanks after the first one making it ``total`` characters.
    Blanks around an entry are allowed, so every entry still parses."""
    joined = ", ".join(entries)
    pad = total - len(joined)
    assert pad >= 0
    return entries[0] + " " * pad + joined[len(entries[0]) :]


def _long_headers() -> dict[str, list[str]]:
    many = ", ".join(["203.0.113.9"] * 10_000)
    # Its last MAX_FORWARDED_CHARS characters parse (the leading blank goes): keeping the tail
    # would give 203.0.113.9.
    tail = _spaced([" 198.51.100.5", *["192.0.2.11"] * 10, "203.0.113.9"], MAX_FORWARDED_CHARS + 1)
    entries = ",".join(["203.0.113.9"] * (MAX_FORWARDED_ENTRIES + 1))
    split = [",".join(["203.0.113.9"] * 17), ",".join(["203.0.113.9"] * 16)]
    return {
        "10 000 entries": [many],
        "MAX + 1 characters": [tail],
        "33 entries": [entries],
        "33 entries over two headers": split,
    }


@pytest.mark.parametrize("header", _long_headers().values(), ids=list(_long_headers()))
def test_a_long_header_is_ignored_whole_and_never_parsed(
    header: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert len(",".join(header)) > MAX_FORWARDED_CHARS or (
        len(",".join(header).split(",")) > MAX_FORWARDED_ENTRIES
    )
    calls: list[str] = []
    monkeypatch.setattr(client_key_calc, "_entry_address", calls.append)
    assert client_key(PROXY, header, TRUSTED) == (PROXY, "peer")
    assert calls == []


@pytest.mark.parametrize("shift", [-1, 0, 1])
def test_the_cut_boundary_forgery_gives_the_peer(shift: int) -> None:
    # The client pads its header (with entries that parse) so that its chosen address ends at the
    # cut; the trusted proxy appends the real address after it. Nothing is cut and parsed, so the
    # chosen address is never the key.
    forged = "198.51.100.7"
    padded = _spaced([*["192.0.2.11"] * 10, forged], MAX_FORWARDED_CHARS + shift)
    assert padded.endswith(forged)
    sent = padded + ", 203.0.113.9"
    key = client_key(PROXY, [sent], TRUSTED)
    assert key == (PROXY, "peer")
    assert key.key != forged


def test_a_header_of_exactly_the_limit_is_read() -> None:
    real = "203.0.113.9"
    sent = _spaced([*["192.0.2.11"] * 30, real], MAX_FORWARDED_CHARS)
    assert len(sent) == MAX_FORWARDED_CHARS
    assert client_key(PROXY, [sent], TRUSTED) == (real, "forwarded")
    entries_at_limit = ",".join(["192.0.2.11"] * (MAX_FORWARDED_ENTRIES - 1) + [real])
    assert client_key(PROXY, [entries_at_limit], TRUSTED) == (real, "forwarded")
