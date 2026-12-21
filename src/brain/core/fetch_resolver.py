"""The real resolver of the fetch layer (``docs/work/M04-1.md`` 7, 15).

:meth:`SystemResolver.resolve` calls the event loop's ``getaddrinfo`` once (``AF_UNSPEC``,
``SOCK_STREAM``, TCP) within ``fetch_dns_timeout_seconds`` and returns the addresses in the
order given, duplicates removed. No answer, an error or a time-out is ``FetchFailed("dns")``; an
answer with a scope identifier is ``FetchRefused("address")``. The fetch layer checks every
answer before any connection, and the transport connects to those addresses only, never by name.
"""

from __future__ import annotations

import asyncio
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address

from brain.core.connector_errors import FetchFailed, FetchRefused

Address = IPv4Address | IPv6Address


class SystemResolver:
    """Resolves through the event loop's ``getaddrinfo`` (the system resolver)."""

    __slots__ = ("_timeout",)

    def __init__(self, timeout: float) -> None:
        self._timeout = timeout

    def __repr__(self) -> str:
        return "<SystemResolver>"

    async def resolve(self, host: str, port: int) -> tuple[Address, ...]:
        failed = False
        try:
            async with asyncio.timeout(self._timeout):
                answers = await asyncio.get_running_loop().getaddrinfo(
                    host,
                    port,
                    family=socket.AF_UNSPEC,
                    type=socket.SOCK_STREAM,
                    proto=socket.IPPROTO_TCP,
                )
        except Exception:
            failed = True  # gaierror, OSError, UnicodeError, the time-out: nothing of it is kept
        if failed:
            raise FetchFailed("dns")
        return parse_answers(answers)


def parse_answers(answers: object) -> tuple[Address, ...]:
    """The addresses of ``getaddrinfo`` answers, in order, duplicates removed."""
    if type(answers) is not list or not answers:
        raise FetchFailed("dns")
    found: list[Address] = []
    for answer in answers:
        address = _address_of(answer)
        if address not in found:
            found.append(address)
    return tuple(found)


def _address_of(answer: object) -> Address:
    if type(answer) is not tuple or len(answer) != 5:
        raise FetchFailed("dns")
    family, sockaddr = answer[0], answer[4]
    if family not in (socket.AF_INET, socket.AF_INET6) or type(sockaddr) is not tuple:
        raise FetchFailed("dns")
    host = sockaddr[0] if sockaddr else None
    if type(host) is not str:
        raise FetchFailed("dns")
    if "%" in host or (family == socket.AF_INET6 and len(sockaddr) >= 4 and sockaddr[3]):
        raise FetchRefused("address")
    try:
        parsed = ip_address(host)
    except ValueError:
        parsed = None
    if parsed is None:
        raise FetchFailed("dns")
    return parsed
