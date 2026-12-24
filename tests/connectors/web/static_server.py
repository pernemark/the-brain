"""A synthetic static web site on loopback, for the scheduled sync tests (M04-5 decision 5).

``StaticServer`` is a standard-library ``ThreadingHTTPServer`` bound to ``127.0.0.1`` on a free
port, started in a thread by the test and stopped by it. It serves ``Page`` values (the same
builders as the replay tests: ``html``, ``status``, ``redirect``) by path, optionally after a
delay, and records every request with the wall time it arrived. Nothing here binds or reaches any
other address; every page is synthetic.
"""

from __future__ import annotations

import http.server
import threading
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Self

from .crawl_support import ROBOTS_OPEN, Page

LOOPBACK = "127.0.0.1"
REASONS = {200: "OK", 301: "Moved Permanently", 403: "Forbidden", 404: "Not Found"}


@dataclass(frozen=True)
class Request:
    """One request the server saw: its method, path (with query), host header and wall time."""

    method: str
    path: str
    host: str
    at: float


class StaticServer:
    """``pages`` maps a path to a ``Page``; an unknown path answers 404. ``delay`` seconds pass
    before each answer (the same for every path).

    ``spans`` holds (path, arrived, answered) of every request, in the order they were answered,
    and ``most_at_once`` the most that were under way together. A request is over just before
    its answer is sent."""

    def __init__(self, pages: dict[str, Page] | None = None, *, delay: float = 0.0) -> None:
        self.pages: dict[str, Page] = {"/robots.txt": ROBOTS_OPEN} | (pages or {})
        self.delay = delay
        self.requests: list[Request] = []
        self.spans: list[tuple[str, float, float]] = []
        self.most_at_once = 0
        self._busy = 0
        self._lock = threading.Lock()
        self._server = http.server.ThreadingHTTPServer((LOOPBACK, 0), _handler(self))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def address(self) -> tuple[str, int]:
        host, port = self._server.server_address[:2]
        return str(host), int(port)

    @property
    def port(self) -> int:
        return self.address[1]

    @property
    def base(self) -> str:
        return f"http://{LOOPBACK}:{self.port}"

    def put(self, path: str, page: Page) -> None:
        with self._lock:
            self.pages[path] = page

    def page(self, path: str) -> Page | None:
        with self._lock:
            return self.pages.get(path)

    def record(self, request: Request) -> None:
        with self._lock:
            self.requests.append(request)

    def enter(self) -> None:
        with self._lock:
            self._busy += 1
            self.most_at_once = max(self.most_at_once, self._busy)

    def leave(self, path: str, arrived: float) -> None:
        with self._lock:
            self._busy -= 1
            self.spans.append((path, arrived, time.time()))

    def log(self) -> list[Request]:
        with self._lock:
            return list(self.requests)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=10)

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()


def _handler(site: StaticServer) -> type[http.server.BaseHTTPRequestHandler]:
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            """Silence the default stderr log."""

        def do_GET(self) -> None:
            arrived = time.time()
            site.record(Request("GET", self.path, self.headers.get("Host", ""), arrived))
            site.enter()
            if site.delay:
                time.sleep(site.delay)
            site.leave(self.path, arrived)
            page = site.page(self.path.split("?", 1)[0]) or Page(404, (), b"not found")
            self.send_response(page.status, REASONS.get(page.status, "Status"))
            for name, value in page.headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(page.body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(page.body)

    return Handler
