"""A local stand-in for the embedding service, on loopback (``docs/work/M08-1.md`` 11).

``EmbeddingsStandIn`` serves ``POST /v1/embeddings`` on ``127.0.0.1`` (port 0) from a stdlib
``ThreadingHTTPServer`` in a thread, with vectors from the fake's function (unnormalised). A test
queues scripted responses (status, reason phrase, headers, raw body, delay, no ``Content-Length``,
a connection closed with no answer) and reads every request it recorded. Synthetic only; it
reaches no network.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any

from brain.core import embeddings_wire as wire
from brain.core.embeddings_errors import EmbeddingsFailed
from brain.testing.fake_embedder import lexical_vector

HOST = "127.0.0.1"
PATH = "/v1/embeddings"


@dataclass(frozen=True)
class Scripted:
    """One scripted response. ``body`` of None means the default answer (valid vectors)."""

    status: int = 200
    reason: str | None = None
    headers: tuple[tuple[str, str], ...] = ()
    body: bytes | None = None
    delay: float = 0.0
    content_length: bool = True
    close: bool = False  # close the connection with no answer
    shuffle: bool = False  # default answer with ``data`` in reverse order
    drip: float = 0.0  # seconds between the bytes of the body


@dataclass(frozen=True)
class Recorded:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class _State:
    dimension: int
    script: deque[Scripted] = field(default_factory=deque)
    requests: list[Recorded] = field(default_factory=list)
    aborted: int = 0  # responses the client cut off before they were written in full
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Server(ThreadingHTTPServer):
    daemon_threads = False
    block_on_close = True

    def __init__(self, state: _State) -> None:
        self.state = state
        self.connections: set[socket.socket] = set()
        super().__init__((HOST, 0), _Handler)

    def get_request(self) -> tuple[socket.socket, Any]:
        connection, address = super().get_request()
        with self.state.lock:
            self.connections.add(connection)
        return connection, address

    def shutdown_request(self, request: Any) -> None:
        with self.state.lock:
            self.connections.discard(request)
        super().shutdown_request(request)

    def drop_connections(self) -> None:
        with self.state.lock:
            open_connections = list(self.connections)
        for connection in open_connections:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        return None

    def do_POST(self) -> None:
        state = self.server.state
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size)
        headers = {name.lower(): value for name, value in self.headers.items()}
        with state.lock:
            state.requests.append(Recorded("POST", self.path, headers, body))
            scripted = state.script.popleft() if state.script else Scripted()
        if scripted.delay and state.stop.wait(scripted.delay):
            self.close_connection = True
            return
        if scripted.close:
            self.close_connection = True
            return
        payload = scripted.body if scripted.body is not None else self._default(body, scripted)
        try:
            self._send(scripted, payload)
        except OSError:
            with state.lock:
                state.aborted += 1
            self.close_connection = True

    def _default(self, body: bytes, scripted: Scripted) -> bytes:
        try:
            _model, texts = wire.parse_request(body)
        except EmbeddingsFailed:
            texts = ()
        vectors = [lexical_vector(text, self.server.state.dimension) for text in texts]
        order = list(reversed(range(len(vectors)))) if scripted.shuffle else None
        return wire.build_response(vectors, order)

    def _send(self, scripted: Scripted, payload: bytes) -> None:
        self.send_response(scripted.status, scripted.reason)
        names = {name.lower() for name, _ in scripted.headers}
        if "content-type" not in names:
            self.send_header("Content-Type", wire.CONTENT_TYPE)
        for name, value in scripted.headers:
            self.send_header(name, value)
        if scripted.content_length:
            self.send_header("Content-Length", str(len(payload)))
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        if scripted.drip:
            for position in range(len(payload)):
                self.wfile.write(payload[position : position + 1])
                self.wfile.flush()
                if self.server.state.stop.wait(scripted.drip):
                    return
            return
        self.wfile.write(payload)
        self.wfile.flush()


class EmbeddingsStandIn:
    """A context manager: the server runs in a thread and is stopped and joined on exit."""

    def __init__(self, dimension: int = 64) -> None:
        self._state = _State(dimension)
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> EmbeddingsStandIn:
        self._server = _Server(self._state)
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        server, thread = self._server, self._thread
        if server is None or thread is None:
            return
        self._state.stop.set()
        server.shutdown()
        server.drop_connections()
        server.server_close()  # joins the handler threads
        thread.join()
        self._server = self._thread = None

    @property
    def host(self) -> str:
        assert self._server is not None
        return str(self._server.server_address[0])

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def requests(self) -> list[Recorded]:
        return self._state.requests

    @property
    def aborted(self) -> int:
        return self._state.aborted

    def queue(self, response: Scripted, times: int = 1) -> None:
        """Answer the next ``times`` requests with ``response``; then the default answer."""
        with self._state.lock:
            self._state.script.extend([response] * times)
