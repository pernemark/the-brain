"""The stub server of the console page: the page's own files with the headers that M13-7 sends, and
API answers from ``fake.py`` or scripted by the test. It records every request.

Run it by hand to look at the page (``docs/developer-commands.md``, "Console page").
"""

from __future__ import annotations

import json
import re
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PAGE = Path(__file__).parents[2] / "src" / "brain" / "console"
TOKEN = "synthetic-operator-token-0123456789"
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; "
        "require-trusted-types-for 'script'; trusted-types 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}
GATE_LIMIT = 20.0


@dataclass(frozen=True)
class Request:
    """One API request: the path without its leading slash, as the contract writes it."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    @property
    def line(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def json(self) -> Any:
        return json.loads(self.body)


@dataclass(frozen=True)
class Answer:
    """An answer: ``body`` is JSON unless it is bytes. ``drop`` loses the connection in the
    middle of the answer (Chrome sends a request again by itself when nothing came at all)."""

    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)
    drop: bool = False

    @property
    def data(self) -> bytes:
        return self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()


def refusal(status: int, code: str, message: str, where: str | None = None) -> Answer:
    return Answer(status, {"error": {"code": code, "field": where, "message": message}})


class Gate:
    """Holds the answer to one request until the test lets it go."""

    def __init__(self) -> None:
        self.arrived = threading.Event()
        self.go = threading.Event()
        self.sent = threading.Event()

    def wait_arrived(self) -> None:
        assert self.arrived.wait(GATE_LIMIT), "the request never came"

    def release(self) -> None:
        """Let it go; when this returns, the stub has written the answer or lost the connection."""
        self.go.set()
        if self.arrived.is_set():
            self.sent.wait(GATE_LIMIT)


Reply = Answer | Callable[[Request], Answer]


class Stub:
    """The server. ``reply`` answers an API request when no script of the test matches it."""

    def __init__(self, reply: Callable[[Request], Answer], token: str = TOKEN) -> None:
        self.reply = reply
        self.token = token
        self.requests: list[Request] = []
        self._scripts: list[tuple[str, re.Pattern[str], Reply | None, Gate | None]] = []
        self._gates: list[Gate] = []
        self._lock = threading.Lock()
        self._server = _Server(("127.0.0.1", 0), _handler(self))
        self.origin = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.02,))
        self._thread.start()

    def once(self, method: str, path: str, reply: Reply) -> None:
        """Answer the next request whose path matches the pattern ``path`` with ``reply``."""
        with self._lock:
            self._scripts.append((method, re.compile(path), reply, None))

    def hold(self, method: str, path: str, reply: Reply | None = None) -> Gate:
        """Hold the next matching request; it gets ``reply``, or the usual answer, on release."""
        gate = Gate()
        with self._lock:
            self._scripts.append((method, re.compile(path), reply, gate))
            self._gates.append(gate)
        return gate

    def answer(self, request: Request) -> tuple[Answer, Gate | None]:
        with self._lock:
            self.requests.append(request)
            found = next(
                (
                    s
                    for s in self._scripts
                    if s[0] == request.method and s[1].fullmatch(request.path)
                ),
                None,
            )
            if found is not None:
                self._scripts.remove(found)
        reply: Reply | None = None
        if found is not None:
            reply = found[2]
            if found[3] is not None:
                found[3].arrived.set()
                found[3].go.wait(GATE_LIMIT)
        if reply is None:
            if request.headers.get("authorization") != f"Bearer {self.token}":
                return Answer(401, {}), found[3] if found is not None else None
            reply = self.reply
        answer = reply if isinstance(reply, Answer) else reply(request)
        return answer, found[3] if found is not None else None

    def lines(self) -> list[str]:
        """Every API request so far, as ``METHOD path``."""
        with self._lock:
            return [request.line for request in self.requests]

    def writes(self) -> list[Request]:
        with self._lock:
            return [request for request in self.requests if request.method != "GET"]

    def forget(self) -> None:
        with self._lock:
            self.requests.clear()

    def close(self) -> None:
        for gate in self._gates:
            gate.release()
        self._server.shutdown()
        self._thread.join()
        self._server.server_close()


class _Server(ThreadingHTTPServer):
    def server_bind(self) -> None:  # the base class asks the resolver for the host's name
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        """An aborted request closes its connection while the stub writes: not an error."""


def _page_file(path: str) -> Path | None:
    name = "index.html" if path == "/" else path.removeprefix("/")
    known = [PAGE / "index.html", *(PAGE / "static").iterdir()]
    return next((file for file in known if file.relative_to(PAGE).as_posix() == name), None)


def _handler(stub: Stub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, format: str, *args: Any) -> None:
            """Quiet."""

        def _send(self, status: int, kind: str, data: bytes, extra: dict[str, str]) -> None:
            self.send_response(status)
            for name, value in {**HEADERS, **extra}.items():
                self.send_header(name, value)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _any(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if not self.path.startswith("/api/"):
                file = _page_file(self.path)
                if file is None:
                    self._send(404, "text/plain", b"", {})
                else:
                    self._send(200, TYPES[file.suffix], file.read_bytes(), {})
                return
            headers = {name.lower(): value for name, value in self.headers.items()}
            answer, gate = stub.answer(Request(self.command, self.path[1:], headers, body))
            try:
                if answer.drop:
                    self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n{")
                    self.close_connection = True
                else:
                    self._send(answer.status, "application/json", answer.data, answer.headers)
            finally:
                if gate is not None:
                    gate.sent.set()

        do_GET = do_POST = do_PUT = do_DELETE = _any

    return Handler
