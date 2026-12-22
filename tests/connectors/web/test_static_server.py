"""The local static server of the scheduled sync tests: loopback only, and its request log."""

from __future__ import annotations

import http.client

import pytest

from .crawl_support import html, text
from .static_server import LOOPBACK, StaticServer


def get(server: StaticServer, path: str) -> tuple[int, bytes]:
    connection = http.client.HTTPConnection(LOOPBACK, server.port, timeout=10)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def test_server_binds_loopback_only() -> None:
    with StaticServer({"/": html(title="Home")}) as server:
        host, port = server.address
        assert host == "127.0.0.1"
        assert 0 < port < 65536
        assert server.base == f"http://127.0.0.1:{port}"
        assert get(server, "/")[0] == 200
    with pytest.raises(ConnectionRefusedError):
        get(server, "/")  # stopped: nothing listens any more


def test_request_log_records_order() -> None:
    pages = {"/": html(title="Home"), "/a": text("alpha")}
    with StaticServer(pages) as server:
        assert get(server, "/robots.txt")[0] == 200
        assert get(server, "/a") == (200, b"alpha")
        assert get(server, "/missing")[0] == 404
        log = server.log()
    assert [(r.method, r.path) for r in log] == [
        ("GET", "/robots.txt"),
        ("GET", "/a"),
        ("GET", "/missing"),
    ]
    assert [r.at for r in log] == sorted(r.at for r in log)
    assert {r.host for r in log} == {f"127.0.0.1:{server.port}"}


def test_a_changed_page_and_a_delay() -> None:
    with StaticServer({"/a": text("one")}, delay=0.05) as server:
        assert get(server, "/a") == (200, b"one")
        server.put("/a", text("two"))
        assert get(server, "/a") == (200, b"two")
        first, second = server.log()
        assert second.at >= first.at
