"""How the console process ends (``docs/work/M13-7.md`` decision 8, criteria 6 to 8): the real
process, a real database and a real directory. Synthetic data only."""

from __future__ import annotations

import signal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from tests.worker.console_process import (
    API,
    ENTERED,
    VALUE,
    ConsoleProcess,
    Site,
    started,
    until,
)

SIGNALS = pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
UNAVAILABLE = {"detail": "unavailable"}


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


def orderly(process: ConsoleProcess, limit: float = 10.0) -> None:
    """It ended by itself in time with exit code 0, and said so last."""
    code, took = process.ended()
    assert code == 0, process.shown()
    assert took < limit
    last = process.last()
    assert (last["msg"], last["exit_code"]) == ("console_stopped", 0)


def lockable(site: Site, source_id: str) -> bool:
    with psycopg.connect(site.url) as conn:
        try:
            conn.execute(
                "SELECT 1 FROM sources WHERE id = %s FOR NO KEY UPDATE NOWAIT", (source_id,)
            )
        except psycopg.errors.LockNotAvailable:
            return False
        return True


def processes(mark: str) -> list[str]:
    """The processes whose command line holds ``mark``."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if mark.encode() in (entry / "cmdline").read_bytes():
                    found.append(entry.name)
            except OSError:
                continue
    return found


# --- criterion 6: an orderly end ------------------------------------------------------------------


@SIGNALS
def test_an_idle_process_ends_at_once(site: Site, number: int) -> None:
    with started(site) as process:
        process.stop(number)
        orderly(process, 5)
        assert process.last()["tasks"] == 0


@SIGNALS
def test_a_request_under_way_gets_its_answer(site: Site, number: int) -> None:
    with started(site, "routes") as process:
        answer = process.later("GET", "/held")
        process.heard("held")
        process.stop(number)
        process.logged("Shutting down")
        process.go()
        assert answer.result(20).json() == {"held": True}
        orderly(process)


@SIGNALS
def test_a_signal_before_the_port_is_open_is_not_lost(site: Site, number: int) -> None:
    with started(site, "early", wait=False) as process:
        process.heard("early")
        process.stop(number)
        process.go()
        orderly(process)


def test_a_store_that_ends_in_time_is_committed(site: Site) -> None:
    with started(site, "hold-rename") as process:
        source = process.add(ENTERED)
        answer = process.later(*process.storing(source))
        process.heard("rename")
        process.stop(signal.SIGTERM)
        process.logged("Shutting down")
        process.go()
        assert answer.result(20).status_code == 200
        orderly(process)
    assert site.file(source["id"]).read_text() == VALUE
    assert lockable(site, source["id"])


def test_a_connection_test_leaves_no_git_process(site: Site) -> None:
    mark = str(site.port)  # of this test alone
    with started(site) as process:
        source = process.add({"do": "git", "mark": mark})
        answer = process.later(*process.testing(source))
        process.heard("git")
        until(lambda: processes(f"3600.{mark}"))
        process.stop(signal.SIGTERM)
        orderly(process)
        cut = answer.result(20)  # by uvicorn, not by the app
        assert not isinstance(cut, httpx.Response) or cut.status_code == 500
        assert process.last()["tasks"] == 0
    assert processes(f"3600.{mark}") == []


# --- criterion 7: a hung store --------------------------------------------------------------------


@SIGNALS
def test_a_hung_store_keeps_its_lock_until_the_process_is_gone(site: Site, number: int) -> None:
    with started(site, "hang-rename", "exit") as process:
        source = process.add(ENTERED)
        source_id = source["id"]
        process.later(*process.storing(source))
        process.heard("rename")
        process.stop(number)
        process.heard("exit 0")
        # The lifespan has ended and the process would now be gone: the store's transaction is as
        # it was, and its file is not there.
        assert "Application shutdown complete." in process.messages()
        assert not lockable(site, source_id)
        assert not site.file(source_id).exists()
        process.go()
        assert process.ended()[0] == 0
        last = process.last()
        assert (last["msg"], last["level"]) == ("console_stopped", "WARNING")
        assert last["tasks"] == 2  # the store, and its transaction (brain.core.own_task)
    until(lambda: lockable(site, source_id))
    # A new process removes the source: nothing is left, and nothing comes later.
    with started(site) as process:
        gone = process.source("DELETE", f"/{source_id}")
        assert (gone["state"], gone["credentials_left"]) == ("removed", False)
        assert list(site.entered.iterdir()) == []


# --- criterion 8: everything else that hangs ------------------------------------------------------


def ask_and_stop(process: ConsoleProcess, said: str, *request: Any) -> Any:
    answer = process.later(*request)
    process.heard(said)
    process.stop(signal.SIGTERM)
    return answer


def test_a_thread_of_the_default_pool_is_not_waited_for(site: Site) -> None:
    with started(site) as process:
        source = process.add({"do": "pool"})
        ask_and_stop(process, "pool", *process.testing(source))
        orderly(process)


def test_a_hung_token_read_is_not_waited_for(site: Site) -> None:
    with started(site, "hold-token") as process:
        answer = ask_and_stop(process, "token", "GET", API)
        orderly(process)
        assert answer.result(20).status_code == 503


def test_requests_that_share_a_hung_read_are_not_waited_for(site: Site) -> None:
    """One read hangs, and twenty wait for the next one, which never begins (M12-103)."""
    with started(site, "hold-token") as process:
        first = process.later("GET", API)
        process.heard("token")
        group = [process.later("GET", API) for _ in range(20)]
        assert process.send("GET", "/healthz").status_code == 200
        process.stop(signal.SIGTERM)
        orderly(process)
        for answer in (first, *group):
            found = answer.result(20)  # one that had not come before the port closed has no answer
            assert not isinstance(found, httpx.Response) or found.status_code == 503
        # The read that hangs and the one that waits for it, however many asked.
        assert process.last()["tasks"] <= 2
        assert not [each for each in process.records() if each["logger"] == "asyncio"]


def test_a_hung_listing_is_not_waited_for(site: Site) -> None:
    with started(site, "hang-listdir") as process:
        ask_and_stop(process, "listdir", "GET", API)
        orderly(process)


def test_a_request_that_ignores_its_cancellation_is_not_waited_for(site: Site) -> None:
    with started(site, "routes") as process:
        ask_and_stop(process, "stuck", "GET", "/stuck")
        orderly(process)
        assert process.last()["tasks"] > 0


def test_a_connection_test_that_ignores_its_cancellation_is_not_waited_for(site: Site) -> None:
    with started(site) as process:
        source = process.add({"do": "ignore"})
        ask_and_stop(process, "ignore", *process.testing(source))
        orderly(process)


def test_the_timer_ends_a_process_whose_pool_does_not_close(site: Site) -> None:
    with started(site, "unclosed") as process:
        process.stop(signal.SIGTERM)
        process.heard("close")
        code, took = process.ended()
        assert (code, took < 10) == (1, True)
        crashed = [r for r in process.records() if r["msg"] == "console_crashed"]
        assert [r["error_type"] for r in crashed] == ["StopTimeout"]
        assert process.last()["msg"] == "console_stopped"


def test_a_pool_whose_close_fails_is_exit_code_one(site: Site) -> None:
    """M13-8 decision 11. uvicorn logs the traceback of the error that leaves the lifespan, so this
    does not use ``started``, which allows none: it holds our fixed text and never the cause's."""
    process = ConsoleProcess(site, "broken-close")
    try:
        process.listening().stop(signal.SIGTERM)
        process.heard("close")
        code, took = process.ended()
        assert (code, took < 5) == (1, True), process.shown()
        found = {r["msg"]: r for r in process.records()}
        assert found["database pool not closed"]["error"] == "ConnectionError"
        assert found["console_crashed"]["error_type"] == "LifespanFailed"
        assert (process.last()["msg"], process.last()["exit_code"]) == ("console_stopped", 1)
        assert "PoolNotClosed" in process.shown()
        assert [c for c in site.canaries() if c in process.shown()] == []
    finally:
        process.close()


def test_an_error_after_the_start_is_exit_code_one(site: Site) -> None:
    with started(site, "routes") as process:
        answer = process.later("GET", "/crash")
        process.heard("pool")
        process.stop(0)  # only the clock: no signal is sent
        code, took = process.ended()
        assert (code, took < 10) == (1, True)
        crashed = [r for r in process.records() if r["level"] == "ERROR"]
        assert [(r["msg"], r["error_type"]) for r in crashed] == [
            ("console_crashed", "RuntimeError")
        ]
        assert process.last()["exit_code"] == 1
        answer.result(20)
