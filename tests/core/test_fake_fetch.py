"""The replay transport, the fake resolver and the fixture format (M04-1 criterion 14)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import (
    Exchange,
    FakeResolver,
    ReplayTransport,
    UnexpectedRequest,
    load_exchanges,
    replay_fetcher,
)
from tests.core.fetch_support import SITE, ok, redirect, rig

pytestmark = pytest.mark.anyio


async def test_matching_by_method_url_and_required_headers() -> None:
    exchanges = [
        Exchange("GET", f"{SITE}/a", 200, (), b"plain"),
        Exchange(
            "GET",
            f"{SITE}/a",
            200,
            (("Content-Type", "application/json"),),
            b"json",
            require=(("Accept", "application/json"),),
        ),
        Exchange("HEAD", f"{SITE}/a", 204),
    ]
    r = rig(list(reversed(exchanges)))
    json_response = await r.fetcher.get(f"{SITE}/a", accept=("application/json",))
    assert json_response.content == b"json"
    assert (await r.fetcher.get("HTTPS://SITE.test:443/a#frag")).content == b"plain"
    assert (await r.fetcher.request("HEAD", f"{SITE}/a")).status == 204
    r.transport.assert_all_used()


async def test_times_and_unexpected_requests() -> None:
    r = rig([ok(f"{SITE}/", times=2)])
    await r.fetcher.get(SITE)
    await r.fetcher.get(SITE)
    with pytest.raises(FetchFailed) as info:
        await r.fetcher.get(SITE)  # a third time: no exchange left, the layer gives "protocol"
    assert info.value.reason == "protocol"
    assert r.transport.unexpected == [f"GET {SITE}/"]
    with pytest.raises(AssertionError):
        r.transport.assert_all_used()
    hop = r.transport.asked[0]
    with pytest.raises(UnexpectedRequest, match=r"site\.test"):
        await r.transport.send(hop)


async def test_assert_all_used_fails_on_unused_exchanges() -> None:
    r = rig([ok(f"{SITE}/"), ok(f"{SITE}/never")])
    await r.fetcher.get(SITE)
    with pytest.raises(AssertionError, match="never"):
        r.transport.assert_all_used()


async def test_the_transport_records_where_each_hop_went() -> None:
    r = rig([redirect(f"{SITE}/a", "https://other.test/b"), ok("https://other.test/b")])
    await r.fetcher.get(f"{SITE}/a", headers={"X-Mine": "1"})
    assert [(h.url, str(h.address)) for h in r.transport.sent] == [
        (f"{SITE}/a", "100.128.0.1"),
        ("https://other.test/b", "100.128.0.1"),
    ]
    assert r.transport.sent[0].header("x-mine") == "1"
    assert r.transport.sent[1].header("x-mine") is None
    assert all(response.closed for response in r.transport.responses)


async def test_a_replayed_redirect_to_an_internal_address_is_still_refused() -> None:
    for target, answers in (
        ("http://127.0.0.1/", {}),
        ("http://inside.test/", {"inside.test": ("192.168.1.1",)}),
    ):
        r = rig([redirect("http://site.test/", target), ok(target)], answers=answers)
        with pytest.raises(FetchRefused) as info:
            await r.fetcher.get("http://site.test/")
        assert info.value.reason == "address"
        assert r.transport.urls_asked() == ["http://site.test/"]


async def test_fake_resolver() -> None:
    resolver = FakeResolver(
        {"a.test": ("100.128.0.1", "2600:db8::1"), "b.test": lambda n: (f"100.128.0.{n + 1}",)}
    )
    assert [str(a) for a in await resolver.resolve("a.test", 443)] == ["100.128.0.1", "2600:db8::1"]
    assert [str(a) for a in await resolver.resolve("b.test", 80)] == ["100.128.0.1"]
    assert [str(a) for a in await resolver.resolve("b.test", 80)] == ["100.128.0.2"]
    with pytest.raises(FetchFailed) as info:
        await resolver.resolve("unknown.test", 80)
    assert info.value.reason == "dns"
    assert resolver.calls == [("a.test", 443), ("b.test", 80), ("b.test", 80), ("unknown.test", 80)]


def _write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


async def test_fixture_format(tmp_path: Path) -> None:
    data = {
        "synthetic": True,
        "exchanges": [
            {
                "method": "GET",
                "url": "HTTPS://Site.test/doc",
                "status": 200,
                "headers": [["Content-Type", "text/plain; charset=utf-8"]],
                "body": "synthetic text",
            },
            {"method": "GET", "url": f"{SITE}/bin", "body_base64": "AAEC", "times": 2},
        ],
    }
    exchanges = load_exchanges(_write(tmp_path, data))
    assert exchanges[0].url == f"{SITE}/doc"
    assert exchanges[0].body == b"synthetic text"
    assert exchanges[1].body == b"\x00\x01\x02"
    assert exchanges[1].times == 2
    fetcher = replay_fetcher(exchanges)
    source = make_source(fetcher=fetcher)
    assert (await source.fetcher.get(f"{SITE}/doc")).charset == "utf-8"
    public = {"source": "public", "exchanges": []}
    assert load_exchanges(_write(tmp_path, public)) == []


@pytest.mark.parametrize(
    "data",
    [
        {"exchanges": []},
        {"synthetic": "true", "exchanges": []},
        {"synthetic": False, "exchanges": []},
        {"source": "private", "exchanges": []},
        [],
    ],
)
def test_fixture_without_the_label_is_refused(tmp_path: Path, data: object) -> None:
    with pytest.raises(ValueError, match="fixture"):
        load_exchanges(_write(tmp_path, data))


async def test_replay_fetcher_with_allow_list_and_answers() -> None:
    transport = ReplayTransport([ok("http://wiki.test:8080/")])
    source = make_source(
        fetcher=replay_fetcher(
            transport,
            source_id=(sid := make_source().id),
            allow=[
                {
                    "sources": [str(sid)],
                    "host": "wiki.test",
                    "ports": [8080],
                    "networks": ["10.0.0.0/8"],
                }
            ],
            answers={"wiki.test": ("10.1.1.1",)},
        ),
        source_id=sid,
    )
    assert (await source.fetcher.get("http://wiki.test:8080/")).status == 200
    other = make_source(
        fetcher=replay_fetcher([ok("http://wiki.test:8080/")], answers={"wiki.test": ("10.1.1.1",)})
    )
    with pytest.raises(FetchRefused):
        await other.fetcher.get("http://wiki.test:8080/")
    transport.assert_all_used()
