"""How the console's process ends with two ports (``docs/work/M13-36.md`` criterion 5): both stop
accepting at once, what is under way at both has the same time to finish, and the app's lifespan
ends after both. Real processes, sockets and database. The end while PostgreSQL does not answer is
in ``test_console_leaving.py``. Synthetic data only."""

from __future__ import annotations

import signal
import socket
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.operations.mcp_edge import AT_ONCE
from tests.worker.console_process import API, ConsoleProcess, Site, started, until
from tests.worker.mcp_port_support import (
    answered,
    call_tool,
    connect,
    open_files,
    refuses,
    request,
    silent,
)
from tests.worker.test_console_requests import asked, row

WAITING = (
    "SELECT count(*) FROM pg_stat_activity"
    " WHERE wait_event_type = 'Lock' AND datname = current_database()"
)


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    found.fields["operator_timeout_seconds"] = 120
    return found


@pytest.fixture
def lock(site: Site) -> Iterator[psycopg.Connection]:
    """Every read of a source waits until this ends its transaction."""
    with psycopg.connect(site.url) as conn:
        yield conn
        conn.rollback()


def held(conn: psycopg.Connection) -> None:
    conn.execute("LOCK TABLE sources IN ACCESS EXCLUSIVE MODE")


def orderly(process: ConsoleProcess) -> None:
    """In time, by itself and not by its timer."""
    code, took = process.ended()
    assert (code, took < 10) == (0, True), process.shown()
    assert "StopTimeout" not in process.shown()
    last = process.last()
    assert (last["msg"], last["exit_code"]) == ("console_stopped", 0)


def places(process: ConsoleProcess, start: str) -> list[int]:
    """Where in the log the records stand that begin so."""
    return [n for n, each in enumerate(process.messages()) if each.startswith(start)]


def test_calls_at_both_ports_finish_after_the_signal(site: Site, lock: psycopg.Connection) -> None:
    token = site.serve_mcp()
    with started(site) as process:
        process.add({})
        held(lock)
        call = process.pool.submit(call_tool, process, token)
        page = process.later("GET", API)
        until(lambda: site.sql(WAITING) == [(2,)])
        process.stop(signal.SIGTERM)
        until(lambda: refuses(site.port) and refuses(site.mcp_port))
        assert process.child.poll() is None
        assert not call.done()
        assert not page.done()
        lock.rollback()
        assert call.result(20).json()["result"]["isError"] is False
        assert page.result(20).status_code == 200
        orderly(process)
        (answer,) = places(process, "tool call")
        (ended,) = places(process, "Waiting for application shutdown.")
        assert answer < ended


def test_calls_that_do_not_finish_have_one_grace_together(
    site: Site, lock: psycopg.Connection
) -> None:
    """One after the other they would take longer than the timer allows. The lifespan, and the pool
    of connections with it, ends only after the last of them."""
    token = site.serve_mcp()
    with started(site) as process:
        process.add({})
        held(lock)
        call = process.pool.submit(answered, lambda: call_tool(process, token))
        page = process.later("GET", API)
        until(lambda: site.sql(WAITING) == [(2,)])
        process.stop(signal.SIGTERM)
        orderly(process)
        assert call.result(20) != 200
        page.result(20)
        noted = [each for each in process.records() if each["msg"] == "tool call"]
        assert [each["outcome"] for each in noted] == ["cancelled"]
        (cancelled,) = places(process, "Cancel ")  # once, for both ports
        (ended,) = places(process, "Waiting for application shutdown.")
        assert cancelled < ended


@pytest.mark.parametrize("finish", [True, False], ids=["they finish", "they do not"])
def test_calls_at_both_ports_and_the_test_of_a_source(
    site: Site, lock: psycopg.Connection, tmp_path: Path, finish: bool
) -> None:
    """The test that a client asked for (M13-29) is a task of the lifespan: it goes on while the
    calls at both ports have their time, and is stopped after it, within the same limit. Calls that
    are cut then may still end beside it: uvicorn does not wait for those that it has cancelled."""
    token = site.serve_mcp()
    with started(site) as process:
        source = process.add({"do": "once", "mark": str(tmp_path / "canary-mark")})
        number = asked(process, token, source)
        process.heard("once")
        held(lock)
        call = process.pool.submit(answered, lambda: call_tool(process, token))
        page = process.later("GET", API)
        until(lambda: site.sql(WAITING) == [(2,)])
        process.stop(signal.SIGTERM)
        until(lambda: refuses(site.port) and refuses(site.mcp_port))
        assert row(site, number) == ("running", None)
        if finish:
            lock.rollback()
            assert call.result(20) == 200
            assert page.result(20).status_code == 200
        orderly(process)
        call.result(20)
        page.result(20)
        requests = places(process, "operator request")
        noted = [process.records()[each]["event"] for each in requests]
        assert noted[-1] == "ended"
        assert places(process, "tool call" if finish else "Cancel ")[-1] < requests[-1]
    assert row(site, number) == ("failed", "stopped")


def test_silent_connections_do_not_keep_the_process(site: Site) -> None:
    site.serve_mcp()
    with started(site, "patient") as process:
        before = open_files(process)
        with silent(site.mcp_port, 64):
            until(lambda: open_files(process) >= before + 64)
            process.stop(signal.SIGTERM)
            orderly(process)
            assert places(process, "Cancel ") == []


@pytest.mark.parametrize("slow_page", [False, True], ids=["alone", "beside the page"])
def test_answers_that_nobody_reads_do_not_keep_the_process(
    site: Site, lock: psycopg.Connection, slow_page: bool
) -> None:
    token = site.serve_mcp()
    with started(site, "narrow") as process:
        clients: list[socket.socket] = []
        try:
            head, body = request(token, method="tools/list")
            for _ in range(AT_ONCE):
                client = connect(site.mcp_port, small=True)
                clients.append(client)
                client.sendall(head + body)
            # All the places are taken, and stay so.
            until(lambda: answered(lambda: call_tool(process, token)) == 503)
            if slow_page:
                held(lock)
                page = process.later("GET", API)
                until(lambda: site.sql(WAITING) == [(1,)])
            process.stop(signal.SIGTERM)
            orderly(process)
            if slow_page:
                page.result(20)
        finally:
            for client in clients:
                client.close()


@pytest.mark.parametrize("path", ["/end/0", "/end/1", "/break/0", "/break/1"])
def test_a_listener_that_ends_by_itself_ends_the_process(site: Site, path: str) -> None:
    """Closed, or no longer listened on for the system: asyncio's own records of the latter have a
    traceback, so this does not use ``started``, which allows none."""
    site.serve_mcp()
    process = ConsoleProcess(site, "routes").listening()
    try:
        assert process.send("GET", path).status_code == 200
        process.stop(0)  # only the clock: no signal is sent
        code, _ = process.ended()
        assert code == 1, process.shown()
        crashed = [each for each in process.records() if each["msg"] == "console_crashed"]
        assert [each["error_type"] for each in crashed] == ["ListenerEnded"]
        assert (process.last()["msg"], process.last()["exit_code"]) == ("console_stopped", 1)
        assert [each for each in site.canaries() if each in process.shown()] == []
    finally:
        process.close()
