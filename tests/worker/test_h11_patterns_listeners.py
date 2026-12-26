"""One line of blanks at each listener, in real processes (criterion 3 of ``docs/work/M12-102.md``).

Each process is started by its own entry point, and nothing of the tests runs in it: so h11's
patterns were replaced before the first head was parsed. What counts is the CPU that the process
used, from ``/proc``, and not how long an answer took. Loopback and synthetic data only.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.worker.console_process import LIMIT, REPO, Site, free_port, until
from tests.worker.mcp_port_support import connect, everything, request

BLANKS = b" " * 31_000
"""Not more: from M12-98 on a longer head is refused by its length and proves nothing here."""
OPERATOR_BLANKS = b" " * 15_900  # the most that the operator MCP server's port lets h11 see
CPU = 0.3
"""Seconds of CPU for all lines of a port. With h11's own patterns the header alone takes over two,
and the chunk's line alone about 0.7; with the item's all of them take less than 0.05."""
POST = b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer canary-wrong\r\n"
CHUNKED = POST + b"Transfer-Encoding: chunked\r\n\r\n"
FIRST, LAST = b"1\r\nx\r\n", b"0\r\n"


def header(blanks: bytes) -> bytes:
    return POST + b"a:" + blanks + b"a\0\r\n\r\n"


def trailer(blanks: bytes) -> bytes:
    return CHUNKED + FIRST + LAST + b"a:" + blanks + b"a\0\r\n\r\n"


def chunk(blanks: bytes) -> bytes:
    """h11 matches the line of a chunk only once its CRLF has come."""
    return CHUNKED + b"1;x" + blanks + b"\n\r\n"


def cpu_of(child: subprocess.Popen[bytes]) -> float:
    """The seconds of CPU that the process has used, in all its threads."""
    fields = Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


@contextlib.contextmanager
def running(site: Site, module: str, *ports: int) -> Iterator[subprocess.Popen[bytes]]:
    """``python -m module``, once each of its ports takes connections."""
    with (site.secrets / "log").open("w+b") as log:
        child = subprocess.Popen(
            [sys.executable, "-m", module], cwd=REPO, env=site.env(), stdout=log, stderr=log
        )

        def listens(port: int) -> bool:
            assert child.poll() is None, (site.secrets / "log").read_text()
            with contextlib.suppress(ConnectionError):
                connect(port).close()
                return True
            return False

        try:
            for port in ports:
                until(lambda port=port: listens(port))  # type: ignore[misc]
            yield child
        finally:
            child.kill()
            child.wait(LIMIT)


def answer(port: int, data: bytes) -> bytes:
    """What the server says until it closes the connection."""
    with connect(port) as client:
        with contextlib.suppress(ConnectionError):  # it may close before it has read everything
            client.sendall(data)
        return everything(client)


def refused(port: int, data: bytes) -> str:
    """How the server refused it: by its status, or by closing the connection without one."""
    said = answer(port, data)
    assert said == b"" or said.startswith(b"HTTP/1.1 4"), said[:200]
    return said[9:12].decode() or "closed"


BY_H11 = ("400", "closed")


def serves(port: int) -> bool:
    return httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=LIMIT).status_code == 200


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    made = Site(own_database_url, tmp_path)
    made.identity()
    return made


@pytest.mark.parametrize(
    "module", ["brain.api", "brain.mcp", "brain.operations", "brain.worker.console"]
)
def test_no_line_of_blanks_costs_a_listener_anything(site: Site, module: str) -> None:
    port = site.port
    if module in ("brain.api", "brain.mcp"):
        port = site.fields["http_port"] = free_port()
    with running(site, module, port) as child:
        # The first request of a kind loads what it needs, which is not what is measured.
        assert serves(port)
        for line in (header, trailer, chunk):
            assert refused(port, line(b" ")) in BY_H11, line.__name__
        before = cpu_of(child)
        assert refused(port, header(BLANKS)) in BY_H11
        # Only the MCP server waits for a body: the others answer before h11 has the whole line.
        late = BY_H11 if module == "brain.mcp" else (*BY_H11, "404")
        for line in (trailer, chunk):
            assert refused(port, line(BLANKS)) in late, line.__name__
        assert cpu_of(child) - before < CPU
        assert serves(port)


def test_no_line_of_blanks_costs_the_operator_mcp_port_anything(site: Site) -> None:
    """Ten of each, since one is short here. No trailer: that request is answered after 8 KiB,
    before h11 has the whole line. A chunk's line gets there in all but a few of the ten: the
    ``401`` can be the first."""
    token = site.serve_mcp()
    with running(site, "brain.worker.console", site.port, site.mcp_port) as child:
        plain = b"".join(request(token, [("Connection", "close")], method="tools/list"))
        assert answer(site.mcp_port, plain).startswith(b"HTTP/1.1 200 ")
        assert refused(site.mcp_port, header(b" ")) in BY_H11
        assert refused(site.mcp_port, chunk(b" ")) in (*BY_H11, "401")
        before = cpu_of(child)
        for _ in range(10):
            assert refused(site.mcp_port, header(OPERATOR_BLANKS)) in BY_H11
            assert refused(site.mcp_port, chunk(OPERATOR_BLANKS)) in (*BY_H11, "401")
        assert cpu_of(child) - before < CPU
        assert answer(site.mcp_port, plain).startswith(b"HTTP/1.1 200 ")
