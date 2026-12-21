"""The real resolver, with the event loop's ``getaddrinfo`` replaced by a stub (M04-1 7, 15).

No test calls the real resolver with a name: the stub answers, and netguard blocks any lookup
that would reach the system resolver.
"""

from __future__ import annotations

import asyncio
import socket
from ipaddress import ip_address
from typing import Any

import pytest

from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_resolver import SystemResolver, parse_answers

pytestmark = pytest.mark.anyio

V4 = socket.AF_INET
V6 = socket.AF_INET6
TCP = (socket.SOCK_STREAM, socket.IPPROTO_TCP, "")


def _stub(monkeypatch: pytest.MonkeyPatch, result: Any, calls: list[Any]) -> None:
    loop = asyncio.get_running_loop()

    async def getaddrinfo(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            return await result()
        return result

    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


async def test_arguments_and_order_with_duplicates_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    answers = [
        (V6, *TCP, ("2600:db8::1", 443, 0, 0)),
        (V4, *TCP, ("100.128.0.1", 443)),
        (V6, *TCP, ("2600:db8::1", 443, 0, 0)),
        (V4, *TCP, ("100.128.0.2", 443)),
    ]
    _stub(monkeypatch, answers, calls)
    found = await SystemResolver(1.0).resolve("site.test", 443)
    assert found == (
        ip_address("2600:db8::1"),
        ip_address("100.128.0.1"),
        ip_address("100.128.0.2"),
    )
    assert calls == [
        (
            ("site.test", 443),
            {"family": socket.AF_UNSPEC, "type": socket.SOCK_STREAM, "proto": socket.IPPROTO_TCP},
        )
    ]


@pytest.mark.parametrize(
    "sockaddr",
    [("fe80::1%eth0", 443, 0, 2), ("fe80::1", 443, 0, 2), ("fd00::1%3", 443, 0, 0)],
)
async def test_scope_identifiers_are_refused(
    monkeypatch: pytest.MonkeyPatch, sockaddr: tuple[object, ...]
) -> None:
    _stub(monkeypatch, [(V6, *TCP, sockaddr)], [])
    with pytest.raises(FetchRefused) as info:
        await SystemResolver(1.0).resolve("site.test", 443)
    assert info.value.reason == "address"


@pytest.mark.parametrize(
    "result",
    [
        socket.gaierror(socket.EAI_NONAME, "LEAK name not known"),
        OSError("LEAK"),
        UnicodeError("LEAK"),
        [],
        [(socket.AF_UNIX, *TCP, "/tmp/x")],
        [(V4, *TCP, ("not-an-address", 1))],
        [(V4, *TCP, ())],
        [("bad",)],
        None,
    ],
)
async def test_errors_are_dns(monkeypatch: pytest.MonkeyPatch, result: Any) -> None:
    _stub(monkeypatch, result, [])
    with pytest.raises(FetchFailed) as info:
        await SystemResolver(1.0).resolve("site.test", 443)
    assert info.value.reason == "dns"
    assert "LEAK" not in repr(info.value)
    assert info.value.__context__ is None


async def test_time_out_is_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never() -> None:
        await asyncio.Event().wait()

    _stub(monkeypatch, never, [])
    with pytest.raises(FetchFailed) as info:
        await SystemResolver(0.05).resolve("site.test", 443)
    assert info.value.reason == "dns"


async def test_cancellation_is_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def never() -> None:
        await asyncio.Event().wait()

    _stub(monkeypatch, never, [])
    task = asyncio.create_task(SystemResolver(30).resolve("site.test", 443))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_parse_answers_directly() -> None:
    assert parse_answers([(V4, *TCP, ("127.0.0.1", 0))]) == (ip_address("127.0.0.1"),)
    with pytest.raises(FetchFailed):
        parse_answers(())


async def test_the_real_lookup_of_a_name_is_blocked_by_netguard() -> None:
    with pytest.raises(FetchFailed) as info:
        await SystemResolver(1.0).resolve("example.test", 443)
    assert info.value.reason == "dns"  # the guard raised; the resolver mapped it
