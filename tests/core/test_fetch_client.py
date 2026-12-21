"""The fetcher's contract: arguments, the default no-network fetcher, ``Source.fetcher``, the
re-exports, deadlines and cancellation (M04-1 criteria 1, 2 and 8)."""

from __future__ import annotations

import asyncio
import pickle
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest

from brain.core import connector_api, engine_source
from brain.core.connector_api import (
    Fetcher,
    FetchFailed,
    FetchRefused,
    InvalidValue,
    ItemTooLarge,
    ResponseTooLarge,
    Source,
)
from brain.core.connector_errors import FAILED_REASONS, REFUSED_REASONS
from brain.core.fetch_client import no_network
from brain.core.fetch_settings import FetchPolicy, for_source, no_network_policy
from brain.core.secret_refs import no_secrets
from brain.testing.fake_connector import make_source
from brain.testing.fake_fetch import Exchange, FakeResolver, ReplayTransport
from tests.core.fetch_support import SITE, SOURCE, ok, redirect, rig, settings

pytestmark = pytest.mark.anyio


def test_the_contract_re_exports_the_layer_and_nothing_else() -> None:
    for name in (
        "Fetcher",
        "HttpResponse",
        "Credential",
        "PinnedTarget",
        "FetchRefused",
        "FetchFailed",
        "ResponseTooLarge",
        "MAX_REQUEST_BODY",
        "MAX_RESPONSE_HEADERS",
        "MAX_RESPONSE_HEADER_BYTES",
        "MAX_HEADER_VALUE_BYTES",
        "MAX_REQUEST_HEADERS",
        "MAX_DNS_ADDRESSES",
        "REFUSED_REASONS",
        "FAILED_REASONS",
        "TOO_LARGE_REASONS",
    ):
        assert name in connector_api.__all__, name
        assert hasattr(connector_api, name), name
    for hidden in ("FetchPolicy", "for_source", "HttpTransport", "SystemResolver", "Hop"):
        assert hidden not in connector_api.__all__
    assert connector_api.MAX_REQUEST_BODY == 1024 * 1024
    assert connector_api.MAX_RESPONSE_HEADERS == 100
    assert connector_api.MAX_RESPONSE_HEADER_BYTES == 64 * 1024
    assert connector_api.MAX_HEADER_VALUE_BYTES == 8 * 1024
    assert connector_api.MAX_REQUEST_HEADERS == 32
    assert connector_api.MAX_DNS_ADDRESSES == 32


def test_errors_and_their_reasons() -> None:
    assert set(REFUSED_REASONS) == {
        "url", "scheme", "host", "port", "address", "method", "request_header", "credential",
        "redirect_limit", "redirect_loop", "redirect_downgrade", "redirect_url", "no_network",
    }  # fmt: skip
    assert set(FAILED_REASONS) == {
        "dns", "connect", "tls", "timeout", "protocol", "headers_too_large", "content_type",
        "encoding",
    }  # fmt: skip
    for table in (REFUSED_REASONS, FAILED_REASONS, connector_api.TOO_LARGE_REASONS):
        with pytest.raises(TypeError):
            table["url"] = "LEAK"  # type: ignore[index]
    for reason, text in REFUSED_REASONS.items():
        error = FetchRefused(reason)
        assert error.reason == reason
        assert str(error) == text
        assert error.args == (text,)
        assert pickle.loads(pickle.dumps(error)).reason == reason
    assert ResponseTooLarge().reason == "too_large"
    assert issubclass(ResponseTooLarge, FetchFailed)
    assert not issubclass(ResponseTooLarge, ItemTooLarge)
    for bad in ("too_large", "anything", 1):
        with pytest.raises(ValueError, match="unknown fetch error reason"):
            FetchRefused(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unknown fetch error reason"):
        FetchFailed("too_large")


async def test_no_network_refuses_everything_without_resolving() -> None:
    fetcher = no_network()
    for call in (fetcher.get(SITE), fetcher.request("BAD", 1), fetcher.pin("site.test", 443)):  # type: ignore[arg-type]
        with pytest.raises(FetchRefused) as info:
            await call
        assert info.value.reason == "no_network"


async def test_source_defaults_to_no_network_and_takes_only_the_core_fetcher() -> None:
    source = make_source()
    assert type(source.fetcher) is Fetcher
    with pytest.raises(FetchRefused):
        await source.fetcher.get(SITE)
    plain = Source(uuid4(), "fake", {}, no_secrets())
    with pytest.raises(FetchRefused):
        await plain.fetcher.get(SITE)

    class Lookalike(Fetcher):
        pass

    lookalike = Lookalike(no_network_policy(), FakeResolver({}), ReplayTransport([]))
    for bad in (lookalike, object(), None, "fetcher"):
        with pytest.raises(InvalidValue):
            Source(uuid4(), "fake", {}, no_secrets(), fetcher=bad)  # type: ignore[arg-type]
    assert "fetcher" not in repr(source).lower()
    assert source == Source(source.id, "fake", {}, no_secrets())  # compare=False


def test_fetcher_takes_only_the_core_policy() -> None:
    class Policy(FetchPolicy):
        pass

    real = for_source(settings(), SOURCE)
    fake = Policy(**{f: getattr(real, f) for f in real.__dataclass_fields__})
    for bad in (fake, None, {"network": True}):
        with pytest.raises(TypeError):
            Fetcher(bad, FakeResolver({}), ReplayTransport([]))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        pickle.dumps(Fetcher(real, FakeResolver({}), ReplayTransport([])))


def test_engine_builds_the_real_fetcher_for_the_row() -> None:
    fetcher = engine_source.real_fetcher(settings(), SOURCE)
    assert type(fetcher) is Fetcher
    assert fetcher.user_agent == "brain/0.1.0"
    assert engine_source.fetcher_factory is engine_source.real_fetcher


ARGUMENTS: dict[str, dict[str, Any]] = {
    "method not str": {"method": b"GET"},
    "body not bytes": {"method": "POST", "body": "x"},
    "body with GET": {"body": b"x"},
    "body too large": {"method": "POST", "body": b"x" * (1024 * 1024 + 1)},
    "credential not a Credential": {"credential": "Bearer x"},
    "accept not a tuple": {"accept": ["text/plain"]},
    "accept empty": {"accept": ()},
    "accept upper case": {"accept": ("Text/Plain",)},
    "accept with parameters": {"accept": ("text/plain; q=1",)},
    "accept wildcard type": {"accept": ("*/*",)},
    "max_bytes above the source": {"max_bytes": 50 * 1024 * 1024 + 1},
    "max_bytes zero": {"max_bytes": 0},
    "max_bytes bool": {"max_bytes": True},
    "max_bytes float": {"max_bytes": 10.0},
    "timeout above the setting": {"timeout": 121},
    "timeout zero": {"timeout": 0},
    "timeout bool": {"timeout": True},
    "timeout nan": {"timeout": float("nan")},
    "timeout str": {"timeout": "1"},
    "max_redirects above": {"max_redirects": 6},
    "max_redirects negative": {"max_redirects": -1},
    "max_redirects bool": {"max_redirects": False},
}


@pytest.mark.parametrize("arguments", ARGUMENTS.values(), ids=ARGUMENTS.keys())
async def test_invalid_arguments(arguments: dict[str, Any]) -> None:
    r = rig([ok(f"{SITE}/")])
    method = arguments.pop("method", "GET")
    with pytest.raises(InvalidValue):
        await r.fetcher.request(method, SITE, **arguments)
    assert r.transport.asked == []


async def test_an_unknown_method_is_refused() -> None:
    r = rig([])
    for method in ("PUT", "get", "DELETE", "CONNECT"):
        with pytest.raises(FetchRefused) as info:
            await r.fetcher.request(method, SITE)
        assert info.value.reason == "method"


async def test_post_sends_its_body_with_a_length() -> None:
    r = rig([Exchange("POST", f"{SITE}/api", 200, (), b"done")])
    await r.fetcher.request("POST", f"{SITE}/api", body=b"payload", headers={"X-A": "1"})
    sent = r.transport.sent[0]
    assert sent.body == b"payload"
    assert sent.header("content-length") == "7"


async def test_the_deadline_covers_every_hop() -> None:
    class SlowResolver(FakeResolver):
        async def resolve(self, host: str, port: int) -> Any:
            await asyncio.sleep(0.2)
            return await super().resolve(host, port)

    transport = ReplayTransport([redirect(f"{SITE}/{i}", f"/{i + 1}") for i in range(4)])
    policy = for_source(settings(fetch_dns_timeout_seconds=1), SOURCE)
    fetcher = Fetcher(policy, SlowResolver({"site.test": ("100.128.0.1",)}), transport)
    with pytest.raises(FetchFailed) as info:
        await fetcher.get(f"{SITE}/0", timeout=0.5)
    assert info.value.reason == "timeout"
    assert 1 <= len(transport.asked) < 4


async def test_cancellation_of_the_caller_is_never_swallowed() -> None:
    started = asyncio.Event()

    async def endless() -> AsyncIterator[bytes]:
        started.set()
        while True:
            await asyncio.sleep(0.01)
            yield b"x"

    r = rig([Exchange("GET", f"{SITE}/", 200, (), endless())])
    task = asyncio.create_task(r.fetcher.get(SITE))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(response.closed for response in r.transport.responses)


async def test_an_unexpected_transport_error_is_protocol() -> None:
    class Broken:
        async def send(self, hop: Any) -> Any:
            raise RuntimeError("LEAK internal detail")

    policy = for_source(settings(), SOURCE)
    fetcher = Fetcher(policy, FakeResolver({"site.test": ("100.128.0.1",)}), Broken())
    with pytest.raises(FetchFailed) as info:
        await fetcher.get(SITE)
    assert info.value.reason == "protocol"
    assert info.value.__context__ is None


async def test_head_reads_no_body() -> None:
    r = rig([Exchange("HEAD", f"{SITE}/", 200, (("Content-Length", "99"),), b"ignored")])
    response = await r.fetcher.request("HEAD", SITE)
    assert response.content == b""
    assert response.header("content-length") == "99"
