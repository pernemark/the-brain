"""What one connection at the port of the operator MCP server may cost before its token is looked at
(``docs/work/M13-36.md`` criterion 4, as its second amendment of 2026-12-26 has it): the console's
real process, sockets and database. ``tests/core/test_http_reads.py`` has the class by itself.
Counted are bytes, never seconds. Synthetic data only."""

from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

import pytest

from tests.worker.console_process import LIMIT, ConsoleProcess, Site, started, until
from tests.worker.mcp_port_support import connect, everything, request

READ = 2048
WRONG = "x" * 48


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


def chunked(token: str, body: bytes | None = None, piece: int = 4096) -> tuple[bytes, bytes]:
    """A call as :func:`request` has it, its body (or ``body``) in chunks."""
    head, call = request(token)
    kept = [each for each in head.split(b"\r\n")[:-2] if not each.startswith(b"Content-Length")]
    sent = call if body is None else body
    parts = [sent[at : at + piece] for at in range(0, len(sent), piece)]
    chunks = b"".join(b"%x\r\n%b\r\n" % (len(part), part) for part in parts)
    head = b"\r\n".join([*kept, b"Transfer-Encoding: chunked", b"", b""])
    return head, chunks + b"0\r\n\r\n"


def ask(site: Site, sent: bytes) -> bytes:
    """The answer to a connection of its own."""
    with connect(site.mcp_port) as client:
        with contextlib.suppress(ConnectionError):  # refused before all of it was sent
            client.sendall(sent)
        return everything(client)


def rounds(process: ConsoleProcess) -> None:
    """Many rounds of the event loop, in each of which the other port could read on."""
    for _ in range(20):
        assert process.send("GET", "/healthz").status_code == 200


def test_a_wrong_token_gets_little_of_its_body_read(site: Site) -> None:
    """While its token is looked at, one read is enough of a body in many small chunks
    (``docs/work/M12-98.md`` decision 2)."""
    site.serve_mcp()
    head, body = chunked(WRONG, b"x" * 43_000, 1)
    with started(site, "routes", "hold-token") as process:
        answer = process.pool.submit(ask, site, head + body)
        process.heard("token")
        rounds(process)
        process.go()
        answer.result(LIMIT)
        until(lambda: "operator refused" in process.messages())
        found = process.send("GET", "/reads").json()
        assert len(found["taken"]) == 1
        assert READ <= found["taken"][0] <= len(head) + 2 * READ
        assert 0 < found["largest"] <= READ


def test_a_long_body_goes_through_in_small_reads(site: Site) -> None:
    token = site.serve_mcp()
    size = 320 * 1024
    _, call = request(token, pad=size)
    with started(site, "routes") as process:
        for sent in (request(token, pad=size), chunked(token), chunked(token, call)):
            said, _, rest = ask(site, b"".join(sent)).partition(b"\r\n\r\n")
            assert said.startswith(b"HTTP/1.1 200 ")
            assert json.loads(rest)["result"]["isError"] is False
        assert process.send("GET", "/reads").json()["largest"] <= READ


def test_half_the_head_of_a_chunk_and_the_rest_later(site: Site) -> None:
    token = site.serve_mcp()
    site.fields["operator_timeout_seconds"] = 5  # for a call that hangs
    _, call = request(token, pad=12_000)
    head, body = chunked(token, call, 10_000)
    half = body.index(b"\r\n", 10_006) + 3  # one digit of the second chunk's size
    with started(site, "routes") as process, connect(site.mcp_port) as client:

        def read(size: int) -> bool:
            taken = process.send("GET", "/reads").json()["taken"]
            return bool(taken) and taken[0] == size

        client.sendall(head + body[: half - 1])
        until(lambda: read(len(head) + half - 1))
        rounds(process)  # the edge has taken it, and waits for more
        client.sendall(body[half - 1 : half])
        until(lambda: read(len(head) + half))
        rounds(process)
        client.sendall(body[half:])
        assert everything(client).startswith(b"HTTP/1.1 200 ")


def test_a_head_has_its_limits(site: Site) -> None:
    token = site.serve_mcp()
    head, body = request(token)

    def padded(lines: int, size: int) -> bytes:
        return head[:-2] + (b"X-Pad: ".ljust(size - 2, b"y") + b"\r\n") * lines + b"\r\n" + body

    with started(site, "routes") as process:
        for sent in (padded(300, 20), padded(50, 410)):
            assert ask(site, sent).startswith(b"HTTP/1.1 400 ")
        records = [each for each in process.messages() if each.startswith("operator ")]
        assert records == []  # neither reached the app
        assert max(process.send("GET", "/reads").json()["taken"]) <= 16 * 1024 + READ
        assert ask(site, padded(80, 150)).startswith(b"HTTP/1.1 200 ")


def test_a_refusal_arrives_when_head_and_body_come_apart(site: Site) -> None:
    token = site.serve_mcp()
    refusals = (
        (b"401", request(WRONG, pad=3000)),
        (b"403", request(token, more=[("Origin", "https://page.example.test")], pad=3000)),
    )
    with started(site):
        for turn in range(20):
            for status, (head, body) in refusals:
                with connect(site.mcp_port) as client:
                    client.sendall(head)
                    time.sleep(turn / 10_000)  # between them, before and after the refusal
                    client.sendall(body)
                    assert everything(client).startswith(b"HTTP/1.1 " + status)
