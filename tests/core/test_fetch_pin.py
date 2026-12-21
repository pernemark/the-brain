"""``Fetcher.pin`` for other protocols (M04-1 criterion 12): checks, resolves once, connects
nothing."""

from __future__ import annotations

from ipaddress import ip_address

import pytest

from brain.core.connector_errors import FetchFailed, FetchRefused, InvalidValue
from brain.core.fetch_values import PinnedTarget
from tests.core.fetch_support import PUBLIC, entry, rig

pytestmark = pytest.mark.anyio

SMB = 445
ANSWERS = {"files.test": ("10.20.30.40",), "public-files.test": (PUBLIC,)}
ALLOW = [entry("files.test", [SMB], ["10.20.0.0/16"])]


async def test_smb_port_allowed_only_through_an_entry() -> None:
    r = rig([], answers=ANSWERS, allow=ALLOW)
    target = await r.fetcher.pin("files.test", SMB)
    assert target == PinnedTarget("files.test", SMB, (ip_address("10.20.30.40"),))
    assert r.resolver.calls == [("files.test", SMB)]
    assert r.transport.asked == []
    without = rig([], answers=ANSWERS)
    with pytest.raises(FetchRefused) as info:
        await without.fetcher.pin("public-files.test", SMB)
    assert info.value.reason == "port"
    assert without.resolver.calls == []


async def test_internal_host_refused_without_an_entry() -> None:
    r = rig([], answers=ANSWERS)
    with pytest.raises(FetchRefused) as info:
        await r.fetcher.pin("files.test", 443)
    assert info.value.reason == "address"


async def test_addresses_equal_the_single_answer_and_every_answer_is_checked() -> None:
    r = rig([], answers={"public-files.test": (PUBLIC, "2600:db8::1", PUBLIC)})
    target = await r.fetcher.pin("PUBLIC-FILES.test", 443)
    assert target.host == "public-files.test"
    assert target.addresses == (ip_address(PUBLIC), ip_address("2600:db8::1"), ip_address(PUBLIC))
    mixed = rig([], answers={"m.test": (PUBLIC, "10.20.30.40")}, allow=[])
    with pytest.raises(FetchRefused):
        await mixed.fetcher.pin("m.test", 443)


async def test_literals_and_bad_input() -> None:
    r = rig([], allow=[entry("10.20.30.40", [SMB], ["10.20.0.0/16"])])
    assert (await r.fetcher.pin("10.20.30.40", SMB)).addresses == (ip_address("10.20.30.40"),)
    assert r.resolver.calls == []
    for host, port, reason in (
        ("127.1", 443, "host"),
        ("169.254.169.254", 443, "address"),
        ("[fe80::1]", 443, "address"),
        ("a.test", 0, "port"),
        ("a.test", 70000, "port"),
    ):
        with pytest.raises(FetchRefused) as info:
            await r.fetcher.pin(host, port)
        assert info.value.reason == reason
    bad_inputs: list[tuple[object, object]] = [
        ("a.test", True),
        (b"a.test", 443),
        ("a.test", "443"),
    ]
    for bad_host, bad_port in bad_inputs:
        with pytest.raises(InvalidValue):
            await r.fetcher.pin(bad_host, bad_port)  # type: ignore[arg-type]
    with pytest.raises(FetchFailed) as failed:
        await r.fetcher.pin("unknown.test", 443)
    assert failed.value.reason == "dns"
