"""What each listener reads of a request before anybody has looked at its token
(``docs/work/M12-98.md`` criteria 1 and 3), and how many connections wait for it and are taken in at
once (``docs/work/M12-109.md`` criteria 1 and 3): the read API, the readers' MCP server,
``/metrics`` and the console's own port, each in a process of its own, started by its own entry
point. The reads of the port of the operator MCP server are in ``test_console_mcp_reads.py``. Bytes
and connections are counted, never seconds. Loopback and synthetic data only."""

from __future__ import annotations

import contextlib
import http.client
import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import pytest

from tests.worker.console_process import LIMIT, REPO, Site, free_port, until
from tests.worker.mcp_port_support import connect, everything, request

READ, UNASKED = 2048, 8192
QUEUE, OPERATOR_MCP_QUEUE = 64, 16
"""The decision's numbers, not the module's: whoever changes one there changes it here."""
HEALTH = b"GET /healthz HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
WRONG = "x" * 48
SENT = {
    "brain.api": f"GET /related/{uuid4()}",
    "brain.mcp": "POST /mcp",
    "brain.operations": "GET /metrics",
    "brain.worker.console": "POST /api/sources",
}
"""What a stranger sends to each listener."""
CALLERS = ["brain.api", "brain.mcp"]
CHUNKED = "Transfer-Encoding: chunked\r\n"


class Listener:
    def __init__(self, site: Site, module: str) -> None:
        self.module = module
        self.port: int = site.port
        if module in CALLERS:
            self.port = site.fields["http_port"] = free_port()
        self._notes = site.secrets / "notes"
        self._notes.touch()
        with (site.secrets / "log").open("wb") as log:
            self.child = subprocess.Popen(
                [sys.executable, "-m", "tests.worker.listener_launcher", module, str(self._notes)],
                cwd=REPO,
                env=site.env(),
                stdout=log,
                stderr=log,
            )

    def listens(self) -> bool:
        assert self.child.poll() is None
        with contextlib.suppress(ConnectionError):
            connect(self.port).close()
            return True
        return False

    def notes(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self._notes.read_text().splitlines()]

    def head(self, more: str = "", token: str = WRONG, sent: str = "") -> bytes:
        lines = (
            f"{sent or SENT[self.module]} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
        )
        if self.module == "brain.mcp":
            lines += "Accept: application/json, text/event-stream\r\n"
        return f"{lines}Content-Type: application/json\r\n{more}\r\n".encode()

    def ask(self, sent: bytes, size: int | None = None) -> bytes:
        """The answer to a connection of its own, and all that comes until the server closes it;
        ``sent`` goes whole, or in pieces of ``size`` that the network keeps apart."""
        with connect(self.port) as client:
            with contextlib.suppress(ConnectionError):  # refused before all of it was sent
                step = size or len(sent)
                for at in range(0, len(sent), step):
                    taken = self._taken()
                    client.sendall(sent[at : at + step])
                    until(lambda: self._taken() > taken or self.ended(client))  # noqa: B023
            return everything(client)

    def ended(self, client: Any) -> bool:
        client.settimeout(0)
        try:
            return client.recv(1, 2) is not None  # MSG_PEEK
        except BlockingIOError:
            return False
        except ConnectionError:
            return True
        finally:
            client.settimeout(LIMIT)

    def _taken(self) -> int:
        return sum(each.get("read", 0) for each in self.notes())


@contextlib.contextmanager
def listening(site: Site, module: str) -> Iterator[Listener]:
    listener = Listener(site, module)
    try:
        until(listener.listens)
        yield listener
        reads = [each["read"] for each in listener.notes() if "read" in each]
        assert 0 < max(reads) <= READ
        text = (site.secrets / "log").read_text()
        assert "Traceback" not in text
        assert WRONG not in text
    finally:
        listener.child.kill()
        listener.child.wait(LIMIT)


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    made = Site(own_database_url, tmp_path)
    made.identity()
    return made


@pytest.mark.parametrize("module", SENT)
def test_little_is_read_before_the_token_is_looked_at(site: Site, module: str) -> None:
    with listening(site, module) as listener:
        head = listener.head(CHUNKED)
        said = listener.ask(head + b"1\r\nx\r\n" * 43_000)
        assert module == "brain.mcp" or said.startswith(b"HTTP/1.1 401 "), said[:100]
        *_, begun = (each for each in listener.notes() if "app" in each)
        assert READ <= begun["taken"] <= len(head) + 2 * READ
        if module != "brain.mcp":  # which takes a body before it looks at the token
            assert max(each.get("taken", 0) for each in listener.notes()) <= len(head) + 2 * READ

        head = listener.head("Content-Length: 320000\r\nConnection: close\r\n")
        listener.ask(head + b"x" * 320_000)
        *_, begun = (each for each in listener.notes() if "app" in each)
        assert UNASKED <= begun["taken"] <= len(head) + UNASKED + READ

        requests = sum("app" in each for each in listener.notes())
        lines = "X-Pad: ".ljust(18, "y") + "\r\n"
        said = listener.ask(listener.head(lines * 300))
        assert said.startswith(b"HTTP/1.1 400 ")
        assert sum("app" in each for each in listener.notes()) == requests


def longest() -> tuple[str, str]:
    """The longest search of an honest client, and what it says beside its token: a query of 512
    characters of four bytes each, 100 sources and a forwarded address of 2 KB."""
    sources = ",".join(str(uuid4()) for _ in range(100))
    forwarded = "10.0.0.1, " * 200 + "10.0.0.1"
    query = quote("\U0001f600" * 512)
    more = f"X-Brain-Sources: {sources}\r\nX-Forwarded-For: {forwarded}\r\n"
    return f"GET /search?query={query}", more


@pytest.mark.parametrize("module", CALLERS)
def test_a_long_head_reaches_the_app(site: Site, module: str) -> None:
    """The read API refuses the token, since no authenticator is chosen; the MCP server lists its
    tools to everybody."""
    listing = '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}'
    body = listing if module == "brain.mcp" else ""
    ends = f"Content-Length: {len(body)}\r\nConnection: close\r\n"
    if module == "brain.mcp":
        ends += "MCP-Protocol-Version: 2025-06-18\r\n"

    def lines(count: int, size: int) -> str:
        return ("X-Pad: ".ljust(size - 2, "y") + "\r\n") * count

    with listening(site, module) as listener:
        search, more = longest()
        heads = {
            "the longest search": listener.head(more + ends, "t" * 4096, search),
            "30 KB in 90 lines": listener.head(lines(80, 370) + ends),
            "a value behind 200 blanks": listener.head(f"X-Pad:{' ' * 200}y\r\n{ends}"),
        }
        if module == "brain.mcp":  # it has no such path
            heads["the longest search"] = listener.head(
                f"{more}X-Pad: {search}\r\n{ends}", "t" * 4096
            )
        assert [len(each) > 14_000 for each in heads.values()] == [True, True, False]
        expected = b"HTTP/1.1 200 " if module == "brain.mcp" else b"HTTP/1.1 401 "
        for name, head in heads.items():
            for size in (None, 1400):
                said = listener.ask(head + body.encode(), size)
                assert said.startswith(expected), (name, size, said[:200])
        too_long = listener.head(lines(40, 1024) + ends)
        for size in (None, 1400):
            assert listener.ask(too_long + body.encode(), size).startswith(b"HTTP/1.1 400 ")


def test_the_console_serves_one_connection_as_often_as_it_is_asked(site: Site) -> None:
    """Honest requests and refused ones with large bodies, one after the other."""
    with listening(site, "brain.worker.console") as listener:
        client = http.client.HTTPConnection("127.0.0.1", listener.port, timeout=LIMIT)
        try:
            client.connect()
            held = client.sock

            def send(method: str, token: str, body: bytes = b"") -> int:
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                }
                client.request(method, "/api/sources", body, headers)
                answer = client.getresponse()
                answer.read()
                return answer.status

            for size, count in ((10, 0), (3000, 200), (20_000, 0), (100_000, 5000)):
                source = {
                    "name": f"wiki-{size}",
                    "connector_type": "web",
                    "settings": {"include": [{"host": "a.invalid"}], "note": "y" * size},
                    "schedule": None,
                    "reconcile_schedule": None,
                }
                body = json.dumps(source).encode() + b"\n" * count
                assert send("POST", WRONG, body) == 401
                taken = send("POST", site.token, body)
                assert taken in (201, 422), taken  # read whole, and looked at
                assert send("GET", site.token) == 200
            assert client.sock is held
        finally:
            client.close()


def test_the_operator_port_keeps_its_own_limits(site: Site) -> None:
    """The console's options are the first of it, and its own come over them."""
    token = site.serve_mcp()
    head, body = request(token)
    pad = b"X-Pad: ".ljust(400, b"y") + b"\r\n"
    with listening(site, "brain.worker.console"):
        for count, expected in ((30, b"200"), (50, b"400")):
            with connect(site.mcp_port) as client:
                with contextlib.suppress(ConnectionError):
                    client.sendall(head[:-2] + pad * count + b"\r\n" + body)
                assert everything(client)[9:12] == expected


# --- M12-109: the queue of the connections that wait ----------------------------------------------


@pytest.mark.parametrize("module", SENT)
def test_each_listener_has_a_small_queue(site: Site, module: str) -> None:
    """Seen at the calls that make its sockets listen, in the process."""
    console = module == "brain.worker.console"
    if console:
        site.serve_mcp()
    with listening(site, module) as listener:
        assert listener.ask(HEALTH).startswith(b"HTTP/1.1 200 ")
        asked: dict[int, set[int]] = {}
        for each in listener.notes():
            if "backlog" in each:
                asked.setdefault(each["port"], set()).add(each["backlog"])
    own = {listener.port: {QUEUE}}
    assert asked == own | ({site.mcp_port: {OPERATOR_MCP_QUEUE}} if console else {})


@pytest.mark.parametrize("module", ["brain.api", "brain.operations", "brain.worker.console"])
def test_hundreds_that_wait_are_taken_in_a_queue_at_a_time(site: Site, module: str) -> None:
    """While the event loop is held, hundreds connect and leave. When it goes on, one round of it
    takes in at most the queue (and the one or two that asyncio adds), and whoever came behind them
    is answered."""
    with listening(site, module) as listener, connect(listener.port) as holder:
        holder.sendall(b"GET /hold HTTP/1.1\r\nHost: x\r\n\r\n")
        until(lambda: any("held" in each for each in listener.notes()))
        leaving = [socket.socket() for _ in range(400)]
        try:
            for each in leaving:
                each.setblocking(False)
                each.connect_ex(("127.0.0.1", listener.port))
        finally:
            for each in leaving:
                each.close()
        with socket.socket() as behind:
            behind.setblocking(False)
            behind.connect_ex(("127.0.0.1", listener.port))
            (site.secrets / "notes.go").touch()
            behind.settimeout(LIMIT)
            behind.sendall(HEALTH)
            assert everything(behind).startswith(b"HTTP/1.1 200 ")
        most = max(each.get("taken_in", 0) for each in listener.notes())
        assert QUEUE <= most <= QUEUE + 2
