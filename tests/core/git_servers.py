"""Loopback Git HTTP servers for the mirror store's tests (M05-7). Synthetic repositories only.

:func:`git_server` runs a threaded HTTP/1.1 server on ``127.0.0.1`` that serves the bare
repositories under a root directory: smart HTTP through ``git http-backend`` (CGI), or dumb HTTP
(static files), or a mix, behind TLS from ``trustme`` when given. It records every request (method,
path, ``Host`` and ``Authorization`` headers) and can answer with a redirect or stall. Test code
only: it runs ``git`` with ``subprocess``, which ``src/brain`` may do only in ``git_process``.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import ssl
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

GIT = shutil.which("git") or "/usr/bin/git"
CLEAN_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "LC_ALL": "C",
}


@dataclass(frozen=True)
class Seen:
    method: str
    path: str
    host: str | None
    authorization: str | None


@dataclass
class Behaviour:
    """What the server does. ``mode``: ``smart``, ``dumb`` or ``smart_then_dumb`` (smart until
    the second ``info/refs`` request, dumb from it on). ``redirect`` answers every request
    with 302 to that URL. ``stall`` sleeps that many seconds before answering. ``error_body`` is
    sent with a 500 to every request."""

    mode: str = "smart"
    redirect: str | None = None
    stall: float = 0.0
    error_body: bytes | None = None
    status: int | None = None


@dataclass
class GitServer:
    port: int
    root: Path
    behaviour: Behaviour
    requests: list[Seen] = field(default_factory=list)
    info_refs: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def url(self, host: str, repo: str, scheme: str = "https") -> str:
        return f"{scheme}://{host}:{self.port}/{repo}"


def run_git(*args: str, cwd: Path | None = None, input: bytes | None = None) -> bytes:
    """Run ``git`` in the test process with a clean environment (test helper)."""
    env = dict(CLEAN_ENV, HOME=str(cwd or "/nonexistent"))
    result = subprocess.run(
        [GIT, *args], cwd=cwd, env=env, input=input, capture_output=True, check=True
    )
    return result.stdout


def _handler(state: GitServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            del format, args

        def do_GET(self) -> None:
            self._serve()

        def do_POST(self) -> None:
            self._serve()

        def _body(self) -> bytes:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                chunks = []
                while True:
                    size = int(self.rfile.readline().strip().split(b";")[0], 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.readline()
                return b"".join(chunks)
            length = int(self.headers.get("Content-Length", "0"))
            return self.rfile.read(length) if length else b""

        def _serve(self) -> None:
            behaviour = state.behaviour
            with state.lock:
                state.requests.append(
                    Seen(
                        self.command,
                        self.path,
                        self.headers.get("Host"),
                        self.headers.get("Authorization"),
                    )
                )
            body = self._body() if self.command == "POST" else b""
            if behaviour.stall:
                time.sleep(behaviour.stall)
            if behaviour.redirect is not None:
                self._send(302, b"", (("Location", behaviour.redirect),))
                return
            if behaviour.error_body is not None:
                self._send(behaviour.status or 500, behaviour.error_body, ())
                return
            if behaviour.status is not None:
                self._send(behaviour.status, b"no", ())
                return
            path, _, query = self.path.partition("?")
            smart = behaviour.mode == "smart"
            if behaviour.mode == "smart_then_dumb":
                with state.lock:
                    if path.endswith("/info/refs"):
                        state.info_refs += 1
                    smart = state.info_refs <= 1
            if smart:
                self._cgi(path, query, body)
            else:
                self._static(path)

        def _static(self, path: str) -> None:
            target = (state.root / path.lstrip("/")).resolve()
            if not target.is_relative_to(state.root.resolve()) or not target.is_file():
                self._send(404, b"not found", ())
                return
            self._send(200, target.read_bytes(), (("Content-Type", "application/octet-stream"),))

        def _cgi(self, path: str, query: str, body: bytes) -> None:
            env = dict(
                CLEAN_ENV,
                HOME="/nonexistent",
                GIT_PROJECT_ROOT=str(state.root),
                GIT_HTTP_EXPORT_ALL="1",
                PATH_INFO=path,
                QUERY_STRING=query,
                REQUEST_METHOD=self.command,
                CONTENT_TYPE=self.headers.get("Content-Type", ""),
                CONTENT_LENGTH=str(len(body)),
                REMOTE_ADDR="127.0.0.1",
            )
            protocol = self.headers.get("Git-Protocol")
            if protocol:
                env["GIT_PROTOCOL"] = protocol
            result = subprocess.run(
                [GIT, "http-backend"], env=env, input=body, capture_output=True, check=False
            )
            head, _, payload = result.stdout.partition(b"\r\n\r\n")
            status = 200
            headers: list[tuple[str, str]] = []
            for line in head.split(b"\r\n"):
                name, _, value = line.decode("latin-1").partition(":")
                if name.lower() == "status":
                    status = int(value.strip().split()[0])
                elif name:
                    headers.append((name, value.strip()))
            self._send(status, payload, tuple(headers))

        def _send(self, status: int, payload: bytes, headers: tuple[tuple[str, str], ...]) -> None:
            self.send_response(status)
            for name, value in headers:
                if name.lower() not in ("content-length", "connection"):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            with contextlib.suppress(OSError):
                self.wfile.write(payload)

    return Handler


@contextlib.contextmanager
def git_server(
    root: Path,
    *,
    tls: ssl.SSLContext | None = None,
    behaviour: Behaviour | None = None,
) -> Iterator[GitServer]:
    """A server for the repositories under ``root`` on ``127.0.0.1`` (any free port)."""
    state = GitServer(0, root, behaviour or Behaviour())
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    server.daemon_threads = True
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    state.port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def bare_copy(repository: Path, root: Path, name: str, *, dumb: bool = False) -> Path:
    """A bare clone of ``repository`` at ``root/name`` (``update-server-info`` run for dumb
    serving)."""
    target = root / name
    run_git("clone", "-q", "--bare", "--no-local", "--", str(repository), str(target))
    if dumb:
        run_git("update-server-info", cwd=target)
    return target


def wait_for(check: Callable[[], bool], seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return check()


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
