"""Many clients that leave the operator MCP server (``docs/work/M13-20.md``, the amendment of
2026-12-25): the real process of the console, real sockets, its own pool and real PostgreSQL. The
server never has more of their statements, or of the process's connections, than the bounds say,
and everybody else gets in. Synthetic data only."""

from __future__ import annotations

import asyncio
import json
import secrets
import signal
import socket
import threading
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.operations.mcp_limits import AT_ONCE
from brain.testing.freezing_proxy import freezing_proxy
from brain.worker.console import STOP_SECONDS
from tests.mcp.support import MODERN, MODES, message, protocol_headers
from tests.worker.console_process import API, Site, started, until

POOL = 6
CLIENTS = 45
SEEN = (
    "SELECT count(*), "
    "count(*) FILTER (WHERE state = 'active' AND query ~ 'coverage_items|extraction_stalls'), "
    "count(*) FILTER (WHERE state = 'active' AND query ~ 'coverage_items') "
    "FROM pg_stat_activity WHERE datname = current_database() AND application_name = 'brain'"
)
LOCK = "LOCK TABLE coverage_items, extraction_stalls IN ACCESS EXCLUSIVE MODE"


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.fields["operator_identities"] = '["operator", "operator-mcp"]'
    found.fields["database_pool_max"] = POOL
    found.identity()
    found.identity("operator-mcp")
    return found


def leaves(
    port: int,
    token: str,
    tool: str,
    arguments: Mapping[str, object],
    after: float,
    mode: str = MODERN,
) -> bytes:
    """One call whose client closes its socket after a while. What had come by then."""
    body = json.dumps(message("tools/call", {"name": tool, "arguments": arguments}, mode)).encode()
    headers = [
        *protocol_headers("tools/call", tool, mode),
        ("Authorization", f"Bearer {token}"),
        ("Host", "127.0.0.1"),
        ("Content-Length", str(len(body))),
    ]
    head = "".join(f"{name}: {value}\r\n" for name, value in headers)
    with socket.create_connection(("127.0.0.1", port), 10) as client:
        client.sendall(f"POST /mcp HTTP/1.1\r\n{head}\r\n".encode() + body)
        client.settimeout(after)
        try:
            return client.recv(65536)
        except TimeoutError:
            return b""


class Watch:
    """Counts in a thread of its own, over one connection, until the end of the block."""

    def __init__(self, url: str) -> None:
        self.most = (0, 0, 0)
        self.samples = 0
        self._url = url
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._look)

    def _look(self) -> None:
        with psycopg.connect(self._url, autocommit=True, application_name="test") as conn:
            while not self._over.is_set():
                row = conn.execute(SEEN.encode()).fetchone()
                assert row is not None
                first, second, third = self.most
                self.most = (max(first, row[0]), max(second, row[1]), max(third, row[2]))
                self.samples += 1
                time.sleep(0.01)

    def __enter__(self) -> Watch:
        self._thread.start()
        return self

    def __exit__(self, *error: object) -> None:
        self._over.set()
        self._thread.join()


@pytest.fixture
def locked(site: Site) -> Iterator[None]:
    """Every read of the gaps and of the stalls waits."""
    with psycopg.connect(site.url, application_name="test") as conn:
        conn.execute(LOCK.encode())
        yield
        conn.rollback()


def stubborn(port: int, token: str, tool: str, arguments: Mapping[str, object]) -> None:
    """Asks again after a refusal (``busy``, ``rate_limited``), until it has left a waiting read."""
    deadline = time.monotonic() + 60
    while leaves(port, token, tool, arguments, 0.35):
        assert time.monotonic() < deadline
        time.sleep(0.3)


def test_clients_that_leave_pile_nothing_up_in_the_server(site: Site, locked: None) -> None:
    del locked
    token = "canary-mcp-token-" + secrets.token_hex(24)
    site.write_token(token, "operator_mcp_token")
    calls: list[tuple[str, Mapping[str, object]]] = [
        ("list_gaps", {"timeout_seconds": 120}) if number % 3 == 0 else ("list_stalls", {})
        for number in range(CLIENTS)
    ]
    with started(site) as process:
        process.add({"note": "canary"})
        with Watch(site.url) as watch, ThreadPoolExecutor(6) as clients:
            left = [clients.submit(stubborn, site.port, token, *each) for each in calls]
            others = 0
            while not all(each.done() for each in left):
                assert process.send("GET", API).status_code == 200
                site.sql("SELECT 1")  # the API and the worker connect as anybody does
                others += 1
            for each in left:
                each.result()
        assert min(others, watch.samples) > 10
        connections, statements, long = watch.most
        assert connections <= POOL + AT_ONCE
        assert 1 <= statements <= AT_ONCE
        assert long == 1
        # The tables are still locked, and nothing of theirs is left.
        until(lambda: site.sql(SEEN)[0][1] == 0, 5)
        assert process.send("GET", API).status_code == 200
        process.stop(signal.SIGTERM)
        assert process.ended()[0] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("mode", MODES)
async def test_a_stop_while_the_server_does_not_answer_ends_in_time(
    own_database_url: str, tmp_path: Path, mode: str
) -> None:
    """A call over ``/mcp`` is under way and the path to PostgreSQL freezes. The process does not
    wait for it: at the latest its timer ends it, then with the exit code 1."""
    token = "canary-mcp-token-" + secrets.token_hex(24)
    async with freezing_proxy(own_database_url) as (proxy, proxied):
        site = Site(own_database_url, tmp_path, proxied)
        site.fields["operator_identities"] = '["operator", "operator-mcp"]'
        site.identity()
        site.identity("operator-mcp")
        site.write_token(token, "operator_mcp_token")

        def stops() -> tuple[int, float, dict[str, Any]]:
            with started(site) as process, psycopg.connect(site.url) as conn:
                process.add({"note": "canary"})
                conn.execute(LOCK.encode())
                asked = {"timeout_seconds": 120}
                with ThreadPoolExecutor(1) as clients:
                    stays = clients.submit(leaves, site.port, token, "list_gaps", asked, 20, mode)
                    until(lambda: site.sql(SEEN)[0][2] == 1)
                    proxy.freeze()
                    process.stop(signal.SIGTERM)
                    code, took = process.ended()
                    stays.result()
                assert (code == 1) == ("StopTimeout" in process.shown())
                return code, took, process.last()

        try:
            code, took, last = await asyncio.to_thread(stops)
        finally:
            proxy.thaw()
    assert took < STOP_SECONDS + 2
    assert last["msg"] == "console_stopped"
    assert (code, last["exit_code"]) in ((0, 0), (1, 1))
