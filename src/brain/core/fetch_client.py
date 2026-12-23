"""``Fetcher``: the one HTTP(S) client a connector reaches, through ``Source.fetcher`` (M04-1).

Each hop of a request goes through the same steps for this source: the URL parts are checked
(``fetch_policy``), the port and every address are checked after one resolution
(``address_policy``), the connector's headers and the credential go only where they may
(``docs/work/M04-1.md`` 6), the transport connects only to the checked addresses, and the response
is checked and read within the limits (``fetch_exchange``). A redirect is a new hop. Everything
runs within one total deadline.

Every error leaving :meth:`Fetcher.request` and :meth:`Fetcher.pin` is a fresh
:class:`FetchRefused`, :class:`FetchFailed` or :class:`ResponseTooLarge` with the table's text,
raised with no cause and no context, and the layer logs one record for it (``source_id``,
``reason``, ``hop``). Cancellation is never swallowed (``guard_exceptions``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any, NoReturn
from uuid import UUID

from brain.core import (
    address_policy,
    fetch_exchange,
    fetch_header_policy,
    fetch_hosts,
    guard_exceptions,
)
from brain.core.connector_errors import FetchFailed, FetchRefused, InvalidValue
from brain.core.fetch_adapters import Address, Hop, HopResponse, Resolver, Transport
from brain.core.fetch_call import Call, check_call
from brain.core.fetch_policy import Url, normal_host, parse_url
from brain.core.fetch_settings import FetchPolicy, no_network_policy
from brain.core.fetch_values import HttpResponse, PinnedTarget

logger = logging.getLogger("brain.core.fetch")
FetchError = FetchRefused | FetchFailed


class Fetcher:
    """Fetches for one source under its :class:`FetchPolicy`, with a resolver and a transport."""

    __slots__ = ("_policy", "_resolver", "_transport")

    def __init__(self, policy: FetchPolicy, resolver: Resolver, transport: Transport) -> None:
        if type(policy) is not FetchPolicy:
            raise TypeError("a Fetcher takes the core's fetch policy")
        self._policy = policy
        self._resolver = resolver
        self._transport = transport

    @property
    def user_agent(self) -> str:
        return self._policy.user_agent

    @property
    def source_id(self) -> UUID | None:
        """The source this fetcher was built for (None for ``no_network()``)."""
        return self._policy.source_id

    def http_allowed(self, host: str, port: int) -> bool:
        """An allow-list entry for this source lists ``host`` (normal form) and ``port``: the
        Git mirror store's condition for a plain ``http`` remote (``docs/work/M05-7.md`` 4)."""
        source = self._policy.source_id
        return (
            self._policy.network
            and source is not None
            and bool(address_policy.entries_for(self._policy.entries, source, host, port))
        )

    def plain_http_credentials(self, host: str, port: int) -> bool:
        """A credential may go over plain ``http`` to ``host`` and ``port`` for this source."""
        return self._policy.network and self._policy.plain_http_credentials(host, port)

    def __repr__(self) -> str:
        return "<Fetcher>"

    def __reduce__(self) -> str | tuple[object, ...]:
        raise TypeError("a Fetcher cannot be pickled")

    async def get(
        self,
        url: str,
        *,
        headers: object = None,
        body: object = None,
        credential: object = None,
        accept: object = None,
        max_bytes: object = None,
        timeout: object = None,
        max_redirects: object = None,
    ) -> HttpResponse:
        return await self.request(
            "GET",
            url,
            headers=headers,
            body=body,
            credential=credential,
            accept=accept,
            max_bytes=max_bytes,
            timeout=timeout,
            max_redirects=max_redirects,
        )

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: object = None,
        body: object = None,
        credential: object = None,
        accept: object = None,
        max_bytes: object = None,
        timeout: object = None,
        max_redirects: object = None,
    ) -> HttpResponse:
        """One request with its redirects; see the module docstring."""
        if not self._policy.network:
            return await self._refuse_no_network()
        call = check_call(
            self._policy,
            method,
            url,
            headers=headers,
            body=body,
            credential=credential,
            accept=accept,
            max_bytes=max_bytes,
            timeout=timeout,
            max_redirects=max_redirects,
        )
        error: FetchError
        hop_state = _HopCounter()
        try:
            return await self._deadline(self._run(call, hop_state), call.timeout)
        except (FetchRefused, FetchFailed) as exc:
            error = exc
        except Exception:
            error = FetchFailed("protocol")
        except BaseException as exc:
            if guard_exceptions.propagates(exc, guard_exceptions.cancelling()):
                raise
            error = FetchFailed("protocol")
        self._fail(error, hop_state.hop)

    async def pin(self, host: str, port: int) -> PinnedTarget:
        """``host`` and ``port`` checked for this source, with the addresses of one resolution,
        each checked; opens no connection."""
        if not self._policy.network:
            return await self._refuse_no_network()
        if type(host) is not str or type(port) is not int:
            raise InvalidValue("pin takes a host str and a port int")
        error: FetchError
        try:
            return await self._deadline(self._pin(host, port), self._policy.total_timeout)
        except (FetchRefused, FetchFailed) as exc:
            error = exc
        except Exception:
            error = FetchFailed("protocol")
        except BaseException as exc:
            if guard_exceptions.propagates(exc, guard_exceptions.cancelling()):
                raise
            error = FetchFailed("protocol")
        self._fail(error, 0)

    async def _refuse_no_network(self) -> NoReturn:
        self._fail(FetchRefused("no_network"), 0)

    def _fail(self, error: FetchError, hop: int) -> NoReturn:
        """Log one record and raise a fresh error of the same class and reason, outside any
        ``except`` block, so it has no cause and no context."""
        kind = type(error)
        reason = error.reason
        logger.warning(
            "fetch refused" if issubclass(kind, FetchRefused) else "fetch failed",
            extra={
                "fields": {
                    "source_id": str(self._policy.source_id),
                    "reason": reason,
                    "hop": hop,
                }
            },
        )
        raise kind(reason) from None

    async def _deadline[T](self, work: Coroutine[Any, Any, T], seconds: float) -> T:
        timed_out = False
        try:
            async with asyncio.timeout(seconds):
                return await work
        except TimeoutError:
            timed_out = True
        assert timed_out
        raise FetchFailed("timeout")

    async def _pin(self, host: str, port: int) -> PinnedTarget:
        checked = normal_host(host)
        if not 1 <= port <= 65535:
            raise FetchRefused("port")
        fetch_hosts.check_port(self._policy, checked, port)
        addresses = await fetch_hosts.checked_addresses(self._policy, self._resolver, checked, port)
        return PinnedTarget(checked, port, addresses)

    async def _run(self, call: Call, hops: _HopCounter) -> HttpResponse:
        url = parse_url(call.url)
        headers = fetch_header_policy.check_request_headers(call.headers)
        if call.accept is not None and any(name.lower() == "accept" for name, _ in headers):
            raise FetchRefused("request_header")
        credential = call.credential
        if credential is not None:
            origin = credential.origin_url
            if origin.scheme == "http" and not self._policy.plain_http_credentials(
                origin.host, origin.port
            ):
                raise FetchRefused("credential")
        first_origin = url.origin
        visited = {url.text}
        followed: list[str] = []
        while True:
            fetch_hosts.check_port(self._policy, url.host, url.port)
            addresses = await fetch_hosts.checked_addresses(
                self._policy, self._resolver, url.host, url.port
            )
            same_origin = url.origin == first_origin
            hop = Hop(
                method=call.method,
                url=url,
                addresses=addresses,
                headers=self._layer_headers(url, call) + (headers if same_origin else ()),
                credential=(
                    credential
                    if credential is not None and credential.origin_url.origin == url.origin
                    else None
                ),
                body=call.body,
                policy=self._policy,
            )
            response = await self._transport.send(hop)
            try:
                result = await fetch_exchange.receive(response, call, url)
            finally:
                await response.aclose()
            if isinstance(result, HttpResponse):
                return fetch_exchange.with_history(result, tuple(followed))
            if len(followed) >= call.max_redirects:
                raise FetchRefused("redirect_limit")
            target = fetch_exchange.next_url(url, result)
            if target.text in visited:
                raise FetchRefused("redirect_loop")
            visited.add(target.text)
            followed.append(url.text)
            url = target
            hops.hop += 1

    def _layer_headers(self, url: Url, call: Call) -> tuple[tuple[str, str], ...]:
        own = [
            ("Host", url.authority),
            ("User-Agent", self._policy.user_agent),
            ("Accept-Encoding", "gzip, deflate"),
        ]
        if call.accept is not None:
            own.append(("Accept", ", ".join(call.accept)))
        if call.method == "POST":
            own.append(("Content-Length", str(len(call.body))))
        return tuple(own)


class _HopCounter:
    __slots__ = ("hop",)

    def __init__(self) -> None:
        self.hop = 0


def no_network() -> Fetcher:
    """A fetcher whose every ``request`` and ``pin`` raises ``FetchRefused("no_network")``
    without resolving anything: the default of ``Source.fetcher``."""
    return Fetcher(no_network_policy(), _Nowhere(), _Nowhere())


class _Nowhere:
    async def resolve(self, host: str, port: int) -> tuple[Address, ...]:
        raise FetchRefused("no_network")

    async def send(self, hop: Hop) -> HopResponse:
        raise FetchRefused("no_network")
