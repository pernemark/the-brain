"""The two ports of the console's process (``docs/work/M13-36.md`` criteria 1 and 2): which paths
each has, whatever a request says, and what stops the start. Real processes, sockets and database.
That the MCP library's own client works at the new port is in ``test_console_mcp.py``. Synthetic
data only."""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from brain.worker import console, console_listeners
from tests.console.stub import HEADERS
from tests.worker.console_process import Site, free_port, started, until
from tests.worker.mcp_port_support import connect, everything, refuses, request

NOT_FOUND = b'{"detail":"Not Found"}'
PAGES = [
    *("/", "/static/api.js", "/api/sources", "/api/gaps", "/metrics", "/healthz"),
    *("/readyz", "/mcp/", "/mcp%0A", "/MCP", "//mcp", "/api/../mcp", "/mcp/../api/sources"),
]
SPELLINGS = ["/mcp", "/%6dcp", "/mcp?x=1", "/mcp%0A", "/mcp/", "/api/../mcp", "//mcp", "/mcp%00"]
NOT_SET = "no operator MCP server: BRAIN_OPERATOR_MCP_HTTP_PORT is not set"


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


def raw(
    port: int, method: str, target: str, *lines: str, body: bytes = b""
) -> tuple[int, dict[str, str], bytes]:
    """The answer to a request that is sent as it is."""
    head = [f"{method} {target} HTTP/1.1", *lines, f"Content-Length: {len(body)}"]
    if not any(line.startswith("Host:") for line in lines):
        head.append("Host: 127.0.0.1")
    with connect(port) as client:
        client.sendall("\r\n".join([*head, "Connection: close", "", ""]).encode() + body)
        said, _, rest = everything(client).partition(b"\r\n\r\n")
    status, *found = said.decode("latin-1").split("\r\n")
    headers = {name.lower(): value for name, _, value in (each.partition(": ") for each in found)}
    return int(status.split()[1]), headers, rest


# --- criterion 1: the paths -----------------------------------------------------------------------


def test_each_port_has_its_own_paths_whatever_the_token(site: Site) -> None:
    mine = site.serve_mcp()
    head, body = request(mine)
    with started(site) as process:
        for token in (mine, site.token, None):
            shown = [] if token is None else [f"Authorization: Bearer {token}"]
            for path in PAGES:
                for method in ("GET", "POST"):
                    status, headers, found = raw(site.mcp_port, method, path, *shown)
                    assert (status, found) == (404, NOT_FOUND), (method, path)
                    assert headers["connection"] == "close"
            for path in SPELLINGS:
                for method in ("GET", "POST", "PUT"):
                    status, _, found = raw(site.port, method, path, *shown, body=body)
                    assert (status, found) == (404, NOT_FOUND), (method, path)
            assert raw(site.mcp_port, "GET", "/mcp", *shown)[0] == 405
            assert raw(site.port, "GET", "/healthz", *shown)[0] == 200
        assert raw(site.port, "GET", "/")[0] == 200
        assert process.send("GET", "/api/sources").status_code == 200
        assert process.send("GET", "/metrics").status_code == 200
        with connect(site.mcp_port) as client:
            client.sendall(head + body)
            assert everything(client).startswith(b"HTTP/1.1 200 ")


def test_no_header_changes_which_port_it_is(site: Site) -> None:
    mine = site.serve_mcp()
    _, body = request(mine)
    own, other = f"127.0.0.1:{site.port}", f"127.0.0.1:{site.mcp_port}"
    with started(site):
        for port, elsewhere, path, token in (
            (site.port, other, "/mcp", mine),
            (site.mcp_port, own, "/api/sources", site.token),
            (site.mcp_port, own, "/healthz", site.token),
        ):
            for lines in (
                [f"Host: {elsewhere}"],
                [f"X-Forwarded-Host: {elsewhere}", f"X-Forwarded-Port: {elsewhere[10:]}"],
                [f"Forwarded: host={elsewhere}", "X-Original-URL: /healthz"],
                ["X-Forwarded-Prefix: /mcp", "X-Forwarded-Uri: /mcp", "X-Rewrite-URL: /mcp"],
            ):
                shown = f"Authorization: Bearer {token}"
                for method in ("GET", "POST"):
                    found = raw(port, method, path, *lines, shown, body=body)
                    assert (found[0], found[2]) == (404, NOT_FOUND), (method, path, lines)
            absolute = f"http://{elsewhere}{path}"
            assert raw(port, "GET", absolute, f"Authorization: Bearer {token}")[0] == 404


def test_the_consoles_404_is_an_answer_like_every_other(site: Site) -> None:
    """With the page's headers, the request's id and the record. The body is not waited for."""
    mine = site.serve_mcp()
    with started(site) as process:
        head, _ = request(mine, more=[("X-Request-ID", "of-this-test")])
        with connect(site.port) as client:
            client.sendall(head)  # and no body
            answer = client.recv(1 << 16)
        lines = answer.partition(b"\r\n\r\n")[0].decode().split("\r\n")
        assert lines[0].split()[1] == "404"
        sent = {name.lower(): value for name, _, value in (each.partition(": ") for each in lines)}
        for name, value in {**HEADERS, "X-Request-ID": "of-this-test"}.items():
            assert sent[name.lower()] == value
        record = until(
            lambda: [each for each in process.records() if each.get("request_id") == "of-this-test"]
        )
        assert [(each["msg"], each["route"], each["status"]) for each in record] == [
            ("request", "<unmatched>", 404)
        ]


# --- criterion 2: not set, or not usable ----------------------------------------------------------


def warned(process: Any) -> int:
    return [each["msg"] for each in process.records()].count(NOT_SET)


def test_a_listed_client_without_a_port_is_told_once(site: Site) -> None:
    """Nothing of the secrets is read for it: the file is a pipe that nobody writes to."""
    site.serve_mcp()
    del site.fields["operator_mcp_http_port"]
    (site.secrets / "operator_mcp_token").unlink()
    os.mkfifo(site.secrets / "operator_mcp_token")
    with started(site) as process:
        assert warned(process) == 1
        assert process.send("POST", "/mcp", {}).status_code == 404
        assert refuses(site.mcp_port)
    site.fields["operator_identities"] = '["operator"]'
    with started(site) as process:
        assert warned(process) == 0
    site.fields["operator_identities"] = '["operator", "operator-mcp"]'
    site.fields["operator_mcp_http_port"] = site.mcp_port
    with started(site) as process:
        assert warned(process) == 0


def refused(site: Site) -> str:
    """What a start says that is refused. Nobody has got an answer: no port was ever served."""
    found = site.command("brain.worker.console")
    assert found.returncode == 2, (found.stdout, found.stderr)
    assert "Traceback" not in found.stdout + found.stderr
    assert "console_listening" not in found.stdout
    assert "Waiting for application startup." not in found.stdout
    for canary in site.canaries():
        assert canary not in found.stdout + found.stderr
    return found.stderr


def test_a_taken_port_stops_the_start_and_names_its_setting(site: Site) -> None:
    site.serve_mcp()
    for port, code, setting in (
        (site.mcp_port, "mcp_listener", "BRAIN_OPERATOR_MCP_HTTP_PORT"),
        (site.port, "listener", "BRAIN_OPERATOR_HTTP_PORT"),
    ):
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", port))
            taken.listen()
            said = refused(site)
        assert said == f"console: {console._TEXTS[code]}\n"
        assert setting in said


@pytest.mark.parametrize("value", ["0", "65536", "port", "true"])
def test_a_port_that_is_none_stops_the_start(site: Site, value: str) -> None:
    site.fields["operator_mcp_http_port"] = value
    assert refused(site).startswith("console: invalid settings\n  operator_mcp_http_port: ")


@pytest.mark.parametrize("other", ["operator_http_port", "http_port"])
def test_the_same_port_twice_stops_the_start(site: Site, other: str) -> None:
    site.fields |= {"operator_mcp_http_port": site.mcp_port, other: site.mcp_port}
    said = refused(site)
    assert "operator_mcp_http_port must differ from the two other ports" in said


def test_a_restart_after_connections_that_the_server_closed(site: Site) -> None:
    """The system still remembers these for a minute; the port can be listened on all the same."""
    site.serve_mcp()
    for _ in range(2):
        with started(site) as process:
            for _ in range(5):
                assert raw(site.mcp_port, "GET", "/healthz")[0] == 404
            process.stop(15)
            assert process.ended()[0] == 0


@pytest.mark.anyio
async def test_every_address_of_the_hosts_name_is_listened_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``localhost`` can have two. One that is taken is a refusal, and nothing stays open."""
    port = free_port()
    addresses = ("127.0.0.1", "127.0.0.2")

    def two(*args: object, **more: object) -> list[tuple[Any, ...]]:
        family, kind = socket.AF_INET, socket.SOCK_STREAM
        return [(family, kind, 0, "", (each, port)) for each in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", two)
    config = uvicorn.Config("none", host="two.test", port=port, backlog=16, log_config=None)
    found = await console_listeners._listening(config, "code")
    try:
        assert {each.getsockname() for each in found} == {(each, port) for each in addresses}
        for each in addresses:
            socket.create_connection((each, port), 20).close()
        found.pop().close()
        with pytest.raises(console_listeners.ListenerRefused) as refusal:
            await console_listeners._listening(config, "code")
        assert refusal.value.code == "code"
    finally:
        for left in found:
            left.close()
    for each in addresses:
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection((each, port), 20)
