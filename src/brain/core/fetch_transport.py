"""The real transport of the fetch layer: one HTTP/1.1 connection per hop (M04-1 criterion 7).

The only module under ``src/brain`` that imports ``httpcore``, ``h11`` or ``ssl``
(``tests/test_architecture.py`` rule ``network``). :meth:`HttpTransport.send` first re-checks the
hop (``fetch_adapters.check_hop``) and builds the ``Authorization`` value, then connects to the
hop's checked addresses in order, as IP literals (the name is never given to a resolver), starts
TLS against the URL's host name (SNI and certificate check on the name, never the address) and
sends one request. There is no pool: nothing outlives the hop's response. No proxy, ``.netrc``,
TLS environment variable or cookie is read: ``httpcore``'s connection is used without a pool or
a client, and the TLS context loads OpenSSL's compiled-in default paths, never ``SSL_CERT_FILE``
or ``SSL_CERT_DIR``, plus ``fetch_ca_file``.

Every library error is mapped to a reason; nothing of its text leaves this module. ``httpcore``
traces every request and response header to its loggers at ``DEBUG``;
``brain.core.library_logs.quiet_library_logs`` drops those records at their source (criterion 13)
and runs again when a transport is built.
"""

from __future__ import annotations

import contextlib
import functools
import os
import ssl
from collections.abc import AsyncGenerator, AsyncIterable
from pathlib import Path

import anyio
import httpcore

import brain.core.h11_patterns  # noqa: F401
from brain.core.connector_errors import FetchFailed, FetchRefused
from brain.core.fetch_adapters import Headers, Hop, check_hop
from brain.core.fetch_header_policy import MAX_RESPONSE_HEADER_BYTES
from brain.core.fetch_values import authorization
from brain.core.library_logs import QUIET_LOGGERS as QUIET_LOGGERS
from brain.core.library_logs import quiet_library_logs as quiet_library_logs

HEADERS_TOO_LARGE_HINT = 431
_TIMEOUTS = (
    httpcore.ConnectTimeout,
    httpcore.ReadTimeout,
    httpcore.WriteTimeout,
    httpcore.PoolTimeout,
    TimeoutError,
)


class _Connection(httpcore.AsyncHTTP11Connection):
    # A second line behind the layer's own header limits: h11 stops buffering an incomplete
    # status line and header block here (its error carries the 431 hint).
    MAX_INCOMPLETE_EVENT_SIZE = MAX_RESPONSE_HEADER_BYTES + 16 * 1024


@functools.cache
def tls_context(ca_file: Path | None) -> ssl.SSLContext:
    """TLS 1.2 or later, certificate and host name verified, trusting OpenSSL's compiled-in
    default store (not the environment) and ``ca_file``. Built once per ``ca_file``."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    paths = ssl.get_default_verify_paths()
    if paths.openssl_cafile and os.path.isfile(paths.openssl_cafile):
        context.load_verify_locations(cafile=paths.openssl_cafile)
    if paths.openssl_capath and os.path.isdir(paths.openssl_capath):
        context.load_verify_locations(capath=paths.openssl_capath)
    if ca_file is not None:
        context.load_verify_locations(cafile=str(ca_file))
    context.set_alpn_protocols(["http/1.1"])
    return context


def default_ca_file() -> Path | None:
    """OpenSSL's compiled-in default CA file (not the environment's), when it is a file: the Git
    mirror store builds its CA bundle from it and ``fetch_ca_file``, so Git trusts what the fetch
    layer trusts (``docs/work/M05-7.md`` decision 5)."""
    cafile = ssl.get_default_verify_paths().openssl_cafile
    return Path(cafile) if cafile and os.path.isfile(cafile) else None


def reason_of(error: Exception) -> str:
    """The fetch reason for a library error (by class; never its text)."""
    if isinstance(error, _TIMEOUTS):
        return "timeout"
    if isinstance(error, httpcore.RemoteProtocolError):
        hint = getattr(error.__cause__, "error_status_hint", None)
        return "headers_too_large" if hint == HEADERS_TOO_LARGE_HINT else "protocol"
    if isinstance(error, httpcore.ConnectError):
        return "connect"
    return "protocol"


class _Response:
    """A received status and header block; the body is read through :meth:`chunks`."""

    def __init__(
        self,
        status: int,
        headers: Headers,
        response: httpcore.Response,
        connection: _Connection,
    ) -> None:
        self.status = status
        self.headers = headers
        self._response = response
        self._connection = connection

    async def chunks(self) -> AsyncGenerator[bytes, None]:
        stream = self._response.stream
        assert isinstance(stream, AsyncIterable)
        iterator = stream.__aiter__()
        while True:
            reason = None
            try:
                chunk = await iterator.__anext__()
            except StopAsyncIteration:
                return
            except Exception as error:
                reason = reason_of(error)
            if reason is not None:
                raise FetchFailed(reason)
            yield chunk

    async def aclose(self) -> None:
        for close in (self._response.aclose, self._connection.aclose):
            with contextlib.suppress(Exception):  # the hop is over; nothing returned changes
                await close()


class HttpTransport:
    """Sends a :class:`Hop` over a new connection to one of its checked addresses."""

    __slots__ = ("_backend", "_tls")

    def __init__(self, ca_file: Path | None) -> None:
        quiet_library_logs()
        self._tls = tls_context(ca_file)
        self._backend = httpcore.AnyIOBackend()

    def __repr__(self) -> str:
        return "<HttpTransport>"

    async def send(self, hop: Hop) -> _Response:
        check_hop(hop)
        headers = list(hop.headers)
        if hop.credential is not None:
            headers.append(("Authorization", authorization(hop.credential)))
        reason = None
        try:
            return await self._exchange(hop, headers)
        except (FetchRefused, FetchFailed):
            raise
        except Exception as error:
            reason = reason_of(error)
        raise FetchFailed(reason)

    async def _connect(self, hop: Hop) -> httpcore.AsyncNetworkStream:
        url = hop.url
        timeout = hop.policy.connect_timeout
        stream = None
        reason = "connect"
        for address in hop.addresses:
            try:
                stream = await self._backend.connect_tcp(str(address), url.port, timeout=timeout)
            except Exception as error:
                reason = reason_of(error)
                continue
            break
        if stream is None:
            raise FetchFailed(reason)
        if url.scheme != "https":
            return stream
        name = url.host[1:-1] if url.host.startswith("[") else url.host
        failed = None
        try:
            return await stream.start_tls(self._tls, server_hostname=name, timeout=timeout)
        except Exception as error:
            failed = "timeout" if isinstance(error, _TIMEOUTS) else "tls"
        except BaseException:  # cancelled during the handshake: close the socket, re-raise
            with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
                await stream.aclose()
            raise
        await stream.aclose()
        raise FetchFailed(failed)

    async def _exchange(self, hop: Hop, headers: list[tuple[str, str]]) -> _Response:
        url = hop.url
        scheme = url.scheme.encode("ascii")
        host = url.host.encode("ascii")
        stream = await self._connect(hop)
        connection = _Connection(origin=httpcore.Origin(scheme, host, url.port), stream=stream)
        read = hop.policy.read_timeout
        connect = hop.policy.connect_timeout
        request = httpcore.Request(
            hop.method.encode("ascii"),
            httpcore.URL(scheme=scheme, host=host, port=url.port, target=url.target.encode()),
            headers=[(name.encode("ascii"), value.encode("ascii")) for name, value in headers],
            content=hop.body,
            extensions={
                "timeout": {"connect": connect, "read": read, "write": read, "pool": connect}
            },
        )
        try:
            response = await connection.handle_async_request(request)
        except BaseException:
            await connection.aclose()
            raise
        received = tuple(
            (name.decode("latin-1"), value.decode("latin-1")) for name, value in response.headers
        )
        return _Response(response.status, received, response, connection)
