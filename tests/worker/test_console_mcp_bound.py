"""Who may hold the port of the operator MCP server, and for how long (``docs/work/M13-36.md``
criteria 3 and 4): the console's real process, sockets and database. Counted are connections and
open files, never seconds. Synthetic data only."""

from __future__ import annotations

import contextlib
import json
import signal
import socket
import time
from pathlib import Path

import pytest
from fastapi import FastAPI

from brain.worker import console_listeners
from brain.worker.console_listeners import FULL
from tests.worker.console_process import API, LIMIT, ConsoleProcess, Site, started, until
from tests.worker.mcp_port_support import (
    answered,
    call_tool,
    connect,
    everything,
    open_files,
    request,
    silent,
)

CONNECTIONS, BACKLOG = 64, 16
"""The decision's numbers, not the module's: whoever changes one there changes it here."""
RESERVE = 50
"""Files that the process may have open beside the connections: those that it closes in the next
round of its loop, and its own work."""


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


# --- criterion 3: the bound -----------------------------------------------------------------------


def test_the_bound_closes_the_next_one_and_leaves_the_page_alone(site: Site) -> None:
    token = site.serve_mcp()
    with started(site, "patient") as process:
        source = process.add({})
        site.sql("UPDATE sources SET enabled = true")
        before = open_files(process)
        with silent(site.mcp_port, CONNECTIONS) as held:
            until(lambda: open_files(process) >= before + CONNECTIONS)
            for _ in range(2 * BACKLOG):
                with connect(site.mcp_port) as one_more:
                    assert everything(one_more) == b""
            assert answered(lambda: call_tool(process, token)) == 0
            assert process.send("GET", "/").status_code == 200
            assert process.send("GET", "/healthz").status_code == 200
            assert process.source("POST", f"/{source['id']}/disable", {})["state"] == "draft"
            assert site.sql("SELECT enabled FROM sources") == [(False,)]
            until(lambda: FULL in process.messages())
            assert [each["connections"] for each in process.records() if each["msg"] == FULL] == [
                CONNECTIONS
            ]
            assert "Invalid HTTP request received." not in process.messages()
            for each in held:  # none of them was closed for the others
                each.setblocking(False)
                with pytest.raises(BlockingIOError):
                    each.recv(1)
            held.pop().close()
            assert until(lambda: answered(lambda: call_tool(process, token))) == 200
        # All of them come back: as many again are let in, and stay.
        until(lambda: open_files(process) <= before + 5)
        with silent(site.mcp_port, CONNECTIONS) as held:
            until(lambda: open_files(process) >= before + CONNECTIONS)
            assert answered(lambda: call_tool(process, token)) == 0
            assert process.send("GET", API).status_code == 200


def test_a_queue_of_hundreds_is_let_in_a_few_at_a_time(site: Site) -> None:
    """While the event loop is held, connections pile up at the port. When it goes on it never has
    more of them than the bound and one queue."""
    site.serve_mcp()
    with started(site, "routes", "patient") as process:
        process.send("GET", API)
        before = process.send("GET", "/files").json()["now"]
        held = process.later("GET", "/loop")
        process.heard("loop")
        clients: list[socket.socket] = []

        def come(count: int) -> None:
            for _ in range(count):
                client = socket.socket()
                client.setblocking(False)
                clients.append(client)
                client.connect_ex(("127.0.0.1", site.mcp_port))

        def full() -> bool:
            come(10)  # whoever found the queue full tries again after seconds only
            return FULL in process.messages()

        try:
            come(400)
            process.go()
            assert held.result(LIMIT).status_code == 200
            until(full)
            most = process.send("GET", "/files").json()["most"]
            assert before + CONNECTIONS <= most <= before + CONNECTIONS + BACKLOG + RESERVE
        finally:
            for client in clients:
                client.close()


def test_the_numbers_are_those_of_the_decision() -> None:
    """The reserve of the test above hides a queue that is only somewhat longer."""
    assert (console_listeners.CONNECTIONS, console_listeners.BACKLOG) == (CONNECTIONS, BACKLOG)
    assert console_listeners.HEAD_SECONDS == 10
    port = console_listeners.mcp_config(FastAPI(), 1, {})
    assert port.h11_max_incomplete_event_size == 16 * 1024  # said, though it is h11's own today


def test_the_warning_comes_once_a_minute_at_most() -> None:
    """With a made-up clock."""
    places = console_listeners._Places()
    seen: list[object] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(console_listeners._log, "warning", lambda text, **more: seen.append(text))
        assert all(places.take(0.0) for _ in range(CONNECTIONS))
        assert seen == []
        for now, warnings in ((5.0, 1), (5.0, 1), (64.9, 1), (65.0, 2), (124.9, 2), (500.0, 3)):
            assert not places.take(now)
            assert len(seen) == warnings
        places.give_back()
        assert places.take(501.0)
        assert not places.take(502.0)
        assert len(seen) == 3


# --- criterion 4: the head, and one request -------------------------------------------------------

LATE_AFTER = 1.0  # as the fault `hasty` sets it


def closed_after(client: socket.socket, begun: float, drip: bytes = b"") -> float:
    """The seconds until the server closes the connection without an answer, while ``drip`` is sent
    over and over."""
    client.settimeout(0.1)
    deadline = begun + LIMIT
    while time.monotonic() < deadline:
        try:
            if drip:
                client.sendall(drip)
            assert client.recv(1) == b""
        except TimeoutError:
            continue
        except ConnectionError:
            pass
        return time.monotonic() - begun
    raise AssertionError("never closed")


def test_a_head_that_does_not_end_is_closed(site: Site) -> None:
    token = site.serve_mcp()
    head, _ = request(token)
    with started(site, "hasty") as process:
        for said, drip in ((b"", b""), (head[: len(head) // 2], b""), (head[:-2] + b"X: ", b"x")):
            begun = time.monotonic()
            with connect(site.mcp_port) as client:
                client.sendall(said)
                assert closed_after(client, begun, drip) >= LATE_AFTER
        assert "operator refused" not in process.messages()
        with silent(site.mcp_port, CONNECTIONS):  # they give the places back by themselves
            assert until(lambda: answered(lambda: call_tool(process, token))) == 200


def test_a_slow_body_gets_the_answer_of_the_edge(site: Site) -> None:
    """Its limit is the edge's and longer than that of the head, which was there in time."""
    token = site.serve_mcp()
    site.fields["operator_timeout_seconds"] = 3
    head, body = request(token)
    with started(site, "hasty"), connect(site.mcp_port) as client:
        client.sendall(head + body[:10])
        answer = everything(client)
        assert answer.startswith(b"HTTP/1.1 503 ")
        assert answer.endswith(b'{"detail":"unavailable"}')


def test_a_connection_serves_one_request(site: Site) -> None:
    token = site.serve_mcp()
    head, body = request(token)
    with started(site) as process:
        for sent in (2 * (head + body), head + body):
            with connect(site.mcp_port) as client:
                client.sendall(sent)
                answer = everything(client)
                assert answer.count(b"HTTP/1.1 ") == 1
                said, _, rest = answer.partition(b"\r\n\r\n")
                assert said.startswith(b"HTTP/1.1 200 ")
                assert said.lower().count(b"\r\nconnection: close") == 1
                assert json.loads(rest)["result"]["isError"] is False
                with contextlib.suppress(ConnectionError):
                    client.sendall(head + body)
                assert everything(client) == b""
        process.stop(signal.SIGTERM)
        assert process.ended()[0] == 0  # and all of its records are read
        assert process.messages().count("tool call") == 2


def test_an_early_answer_to_a_small_body_arrives(site: Site) -> None:
    token = site.serve_mcp()
    refusals = (
        (b"401", request("x" * 48, pad=3000)),
        (b"403", request(token, more=[("Origin", "https://page.example.test")], pad=3000)),
    )
    with started(site):
        for _ in range(20):
            for status, (head, body) in refusals:
                with connect(site.mcp_port) as client:
                    client.sendall(head + body)
                    assert everything(client).startswith(b"HTTP/1.1 " + status)


def test_an_upgrade_does_not_leave_the_bound(site: Site) -> None:
    """A WebSocket would be another protocol, without the bound: the port has none."""
    token = site.serve_mcp()
    more = [
        *(("Connection", "Upgrade"), ("Upgrade", "websocket")),
        *(("Sec-WebSocket-Version", "13"), ("Sec-WebSocket-Key", "c3ludGhldGljLWtleS0wMA==")),
    ]
    with started(site), connect(site.mcp_port) as client:
        client.sendall(b"".join(request(token, more=more)))
        assert everything(client).startswith(b"HTTP/1.1 200 ")


def test_the_process_named(site: Site) -> None:
    """What the start says: the ports, and None without the second."""
    for served in (True, False):
        if served:
            site.serve_mcp()
        else:
            del site.fields["operator_mcp_http_port"]
        with started(site) as process:
            assert ports(process) == [(site.port, site.mcp_port if served else None)]


def ports(process: ConsoleProcess) -> list[tuple[int, int | None]]:
    found = [each for each in process.records() if each["msg"] == "console_listening"]
    return [(each["port"], each["mcp_port"]) for each in found]
