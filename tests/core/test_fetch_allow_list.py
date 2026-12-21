"""The operator allow-list: per source, per host, per port, per network (M04-1 criterion 5)."""

from __future__ import annotations

from ipaddress import ip_network

import pytest

from brain.core.address_policy import AllowEntry
from brain.core.connector_errors import FetchRefused
from brain.core.fetch_client import Fetcher
from brain.core.fetch_settings import for_source
from brain.testing.fake_fetch import FakeResolver, ReplayTransport
from tests.core.fetch_support import OTHER_SOURCE, PUBLIC, SOURCE, entry, ok, rig, settings

pytestmark = pytest.mark.anyio

INTERNAL = {"wiki.test": ("10.1.2.3",)}
ALLOW = [entry("wiki.test", [8080], ["10.1.0.0/16"])]


async def _reason(call: object) -> str:
    with pytest.raises(FetchRefused) as info:
        await call  # type: ignore[misc]
    return info.value.reason


async def test_internal_host_allowed_for_its_source_only() -> None:
    allowed = rig([ok("http://wiki.test:8080/")], answers=INTERNAL, allow=ALLOW)
    assert (await allowed.fetcher.get("http://wiki.test:8080/")).status == 200
    other = rig([ok("http://wiki.test:8080/")], answers=INTERNAL, allow=ALLOW, source=OTHER_SOURCE)
    assert await _reason(other.fetcher.get("http://wiki.test:8080/")) == "port"
    other_default_port = rig([ok("http://wiki.test/")], answers=INTERNAL, source=OTHER_SOURCE)
    assert await _reason(other_default_port.fetcher.get("http://wiki.test/")) == "address"
    assert other.transport.asked == []
    assert other_default_port.transport.asked == []


async def test_entry_lists_this_source_among_several() -> None:
    allow = [entry("wiki.test", [8080], ["10.1.0.0/16"], sources=[OTHER_SOURCE, SOURCE])]
    allowed = rig([ok("http://wiki.test:8080/")], answers=INTERNAL, allow=allow)
    assert (await allowed.fetcher.get("http://wiki.test:8080/")).status == 200


async def test_allowed_on_its_listed_port_refused_on_another() -> None:
    allow = [entry("wiki.test", [8080], ["10.1.0.0/16"])]
    on_default_port = rig([ok("http://wiki.test/")], answers=INTERNAL, allow=allow)
    # Port 80 is a default port, but the entry does not list it: the internal address is refused.
    assert await _reason(on_default_port.fetcher.get("http://wiki.test/")) == "address"
    elsewhere = rig([ok("http://wiki.test:9090/")], answers=INTERNAL, allow=allow)
    assert await _reason(elsewhere.fetcher.get("http://wiki.test:9090/")) == "port"
    assert on_default_port.transport.asked == []
    assert elsewhere.transport.asked == []


async def test_refused_when_one_resolved_address_is_outside_the_networks() -> None:
    answers = {"wiki.test": ("10.1.2.3", "10.2.0.1")}
    split = rig([ok("http://wiki.test:8080/")], answers=answers, allow=ALLOW)
    assert await _reason(split.fetcher.get("http://wiki.test:8080/")) == "address"
    with_public = rig(
        [ok("http://wiki.test:8080/")], answers={"wiki.test": ("10.1.2.3", PUBLIC)}, allow=ALLOW
    )
    assert (await with_public.fetcher.get("http://wiki.test:8080/")).status == 200
    assert split.transport.asked == []


async def test_refused_for_another_name_resolving_to_the_same_address() -> None:
    answers = {"wiki.test": ("10.1.2.3",), "alias.test": ("10.1.2.3",)}
    alias = rig([ok("http://alias.test:8080/")], answers=answers, allow=ALLOW)
    assert await _reason(alias.fetcher.get("http://alias.test:8080/")) == "port"
    alias80 = rig([ok("http://alias.test/")], answers=answers, allow=ALLOW)
    assert await _reason(alias80.fetcher.get("http://alias.test/")) == "address"
    literal = rig([ok("http://10.1.2.3:8080/")], allow=ALLOW)
    assert await _reason(literal.fetcher.get("http://10.1.2.3:8080/")) == "port"


async def test_metadata_address_refused_although_an_entry_lists_link_local() -> None:
    with pytest.raises(ValueError, match="fetch_allow") as info:
        settings([entry("meta.test", [80], ["169.254.0.0/16"])])
    assert "169.254" not in str(info.value)
    # Built by hand, the policy refuses it too: forbidden wins over any entry.
    good = settings([entry("meta.test", [80], ["10.0.0.0/8"])])
    policy = for_source(good, SOURCE)
    hand_made = AllowEntry(
        frozenset({SOURCE}), "meta.test", frozenset({80}), (ip_network("169.254.0.0/16"),)
    )
    object.__setattr__(policy, "entries", (hand_made,))
    transport = ReplayTransport([ok("http://meta.test/")])
    fetcher = Fetcher(policy, FakeResolver({"meta.test": ("169.254.169.254",)}), transport)
    assert await _reason(fetcher.get("http://meta.test/")) == "address"
    assert await _reason(fetcher.get("http://169.254.169.254/")) == "address"
    assert await _reason(fetcher.get("http://[::ffff:169.254.169.254]/")) == "address"
    assert transport.asked == []


async def test_entry_host_is_exact() -> None:
    allow = [entry("wiki.test", [80], ["10.0.0.0/8"])]
    answers = {"sub.wiki.test": ("10.1.2.3",), "wiki.test": ("10.1.2.3",)}
    sub = rig([ok("http://sub.wiki.test/")], answers=answers, allow=allow)
    assert await _reason(sub.fetcher.get("http://sub.wiki.test/")) == "address"
    upper = rig([ok("http://wiki.test/")], answers=answers, allow=allow)
    assert (await upper.fetcher.get("http://WIKI.test/")).status == 200


async def test_policy_holds_only_this_sources_entries() -> None:
    both = settings(
        [
            entry("a.test", [80], ["10.0.0.0/8"]),
            entry("b.test", [80], ["10.0.0.0/8"], sources=[OTHER_SOURCE]),
        ]
    )
    assert [e.host for e in for_source(both, SOURCE).entries] == ["a.test"]
    assert [e.host for e in for_source(both, OTHER_SOURCE).entries] == ["b.test"]
