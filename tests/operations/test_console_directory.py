"""A broken or slow credential directory (M13-5 criterion 11, decisions 11 to 13): the answers go
on, nothing else waits, and a hung read holds one thread and never the shutdown."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.core import source_secrets
from brain.core.secret_refs import Secret
from brain.core.source_secrets import store
from brain.operations import console_reads
from tests.operations.console_support import (
    LIST,
    BlockedListing,
    add,
    approve,
    build_console,
    configure,
    directories,
    own,
)
from tests.operations.support import NOW, AConn, fetch, operator, settings

pytestmark = pytest.mark.anyio
REPOSITORY = Path(__file__).resolve().parents[2]


def reader_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == console_reads.THREAD_NAME]


async def until(condition: Any) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.01)


async def ready_source(conn: AConn, changes: dict[str, Any], name: str = "synthetic") -> Any:
    source_id = await add(conn, name)
    await configure(conn, source_id, {"token_ref": own(source_id)})
    await approve(conn, source_id, own(source_id))
    store(settings(**changes), source_id, "token", Secret("synthetic-value"))
    return source_id


@pytest.mark.parametrize("case", ["unset", "missing", "a file", "unreadable"])
async def test_without_a_usable_directory_the_rest_is_answered(
    db_url: str,
    aconn: AConn,
    tmp_path: Path,
    case: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    entered = await ready_source(aconn, changes)
    placed = await add(aconn, "placed", config={"token_ref": "a_placed_file"})
    await approve(aconn, placed, "a_placed_file")
    removed = await add(aconn, "removed", removed_at=NOW)
    used: dict[str, Any] = {**changes}
    if case == "unset":
        used = {"secrets_dir": changes["secrets_dir"]}
    elif case == "missing":
        used["source_secrets_dir"] = tmp_path / "absent"
    elif case == "a file":
        used["source_secrets_dir"] = tmp_path / "plain"
        used["source_secrets_dir"].write_text("x")
    else:

        def refused(_: Any) -> Any:
            raise PermissionError("canary-path")

        monkeypatch.setattr(os, "listdir", refused)
    console = build_console(db_url, **used)
    with caplog.at_level(logging.DEBUG):
        found = await console.list()
    assert found["credential_entry"] is False
    states = {each["name"]: each["credential_state"] for each in found["sources"]}
    assert states == {"synthetic": "missing", "placed": "ready", "removed": "outdated"}
    warned = [
        record.__dict__["fields"]
        for record in caplog.records
        if record.name == "brain.operations.console"
    ]
    assert warned == ([] if case == "unset" else [{"error": "SourceSecretsUnavailable"}])
    detail = await console.detail(entered)
    assert detail["credential_entry"] is False
    (reference,) = detail["source"]["references"]
    assert reference == {"name": "console:token", "stored": False, "stored_at": None}
    assert detail["source"]["credentials_left"] is False
    left = (await console.detail(removed))["source"]["credentials_left"]
    assert left is (case != "unset")  # only a read that worked proves that nothing is left


async def test_an_unset_directory_is_never_read_and_any_other_once_per_answer(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    console, unset = build_console(db_url, **changes), build_console(db_url)
    seen: list[tuple[int, int, str, bool]] = []
    real = source_secrets.held

    def spied(used: Any, ids: Any) -> Any:
        thread = threading.current_thread()
        seen.append((len(ids), console.connections.active, thread.name, thread.daemon))
        return real(used, ids)

    monkeypatch.setattr(source_secrets, "held", spied)
    await unset.list()
    assert seen == []
    await console.list()  # an empty catalog: still read, `credential_entry` says that it works
    for number in range(3):
        source_id = await add(aconn, f"synthetic-{number}")
    await console.list()
    await console.detail(source_id)
    # Off the event loop, in the app's own daemon thread, with no connection borrowed.
    thread = (console_reads.THREAD_NAME, True)
    assert seen == [(0, 0, *thread), (3, 0, *thread), (1, 0, *thread)]
    assert (await console.get(f"{LIST}/not-an-id")).status_code == 404
    assert (await console.get(LIST, console.token("user"))).status_code == 403
    assert len(seen) == 3
    await until(lambda: reader_threads() == [])


async def test_a_blocked_listing_holds_one_thread_and_nothing_else(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    source_id = await ready_source(aconn, changes)
    console = build_console(db_url, **changes)
    assert (await console.detail(source_id))["source"]["credential_state"] == "ready"
    monkeypatch.setattr(console_reads, "directory_timeout_seconds", 3.0)
    blocked = BlockedListing(monkeypatch)
    try:
        started = time.monotonic()
        waiting = [
            asyncio.create_task(console.list() if n % 2 else console.detail(source_id))
            for n in range(20)
        ]
        await until(blocked.entered.is_set)
        await until(lambda: console.connections.borrows == 21)
        # Meanwhile the event loop is free, and so are the connections.
        assert (await fetch(console.app, "/healthz", [])).status_code == 200
        assert (await console.get("/metrics")).status_code == 200
        assert (await console.get(LIST, console.token("user"))).status_code == 403
        await until(lambda: console.connections.active == 0)
        assert not any(task.done() for task in waiting)
        answers = await asyncio.gather(*waiting)
        assert time.monotonic() - started < 3.0 + 5  # the bound and a margin for the CI runner
        assert [each["credential_entry"] for each in answers] == [False] * 20
        assert {each["source"]["credential_state"] for each in answers if "source" in each} == {
            "missing"
        }
        assert reader_threads() == blocked.threads  # one thread, and it is the first
        assert len(blocked.threads) == 1
    finally:
        blocked.release()
    await until(lambda: reader_threads() == [])
    assert len(blocked.threads) == 1  # the 19 that gave up left nothing to run
    found = await console.detail(source_id)
    assert found["credential_entry"] is True
    assert found["source"]["credential_state"] == "ready"
    assert len(blocked.threads) == 2


async def test_a_request_that_waited_gets_its_turn_when_the_read_ends_in_time(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    changes = directories(tmp_path)
    source_id = await ready_source(aconn, changes)
    console = build_console(db_url, **changes)
    blocked = BlockedListing(monkeypatch)
    waiting = [asyncio.create_task(console.detail(source_id)) for _ in range(5)]
    await until(blocked.entered.is_set)
    waiting[0].cancel()  # the client of one is gone; the slot stays usable
    blocked.release()
    answers = await asyncio.gather(*waiting, return_exceptions=True)
    assert isinstance(answers[0], asyncio.CancelledError) or answers[0]["credential_entry"]  # type: ignore[index]
    for each in answers[1:]:
        assert not isinstance(each, BaseException)
        assert each["source"]["credential_state"] == "ready"


async def test_a_thread_that_cannot_start_is_an_unreadable_directory(
    db_url: str, aconn: AConn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await operator(aconn)
    console = build_console(db_url, **directories(tmp_path))
    real = threading.Thread.start

    def refused(thread: threading.Thread) -> None:
        if thread.name == console_reads.THREAD_NAME:
            raise RuntimeError("can't start new thread")
        real(thread)

    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refused)
        for _ in range(2):
            assert (await console.list())["credential_entry"] is False
    assert (await console.list())["credential_entry"] is True  # the slot was given back


async def line_of(child: subprocess.Popen[str]) -> str:
    """The child's next line. Bounded: the test fails, and kills the child, when none comes."""
    assert child.stdout is not None
    async with asyncio.timeout(30):
        return await asyncio.to_thread(child.stdout.readline)


async def test_a_hung_read_does_not_hold_the_shutdown(
    db_url: str, aconn: AConn, tmp_path: Path
) -> None:
    """The process gets SIGTERM while a request waits for a listing that never returns: the request
    is answered within its bound, then the process ends. Nothing joins the hung thread."""
    await operator(aconn)
    changes = {key: str(path) for key, path in directories(tmp_path).items()}
    child = subprocess.Popen(
        [sys.executable, "-m", "tests.operations.console_child"],
        cwd=REPOSITORY,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdin is not None
        child.stdin.write(json.dumps({"url": db_url, **changes}) + "\n")
        child.stdin.flush()
        port, token = json.loads(await line_of(child))
        async with httpx.AsyncClient(timeout=20) as client:
            request = asyncio.create_task(
                client.get(
                    f"http://127.0.0.1:{port}{LIST}", headers={"Authorization": f"Bearer {token}"}
                )
            )
            assert await line_of(child) == "blocked\n"
            child.send_signal(signal.SIGTERM)
            started = time.monotonic()
            response = await request
        assert response.status_code == 200
        assert response.json()["credential_entry"] is False
        code = await asyncio.to_thread(child.wait, 15)
        assert time.monotonic() - started < 10
        assert code in (0, -signal.SIGTERM)  # uvicorn hands the signal on after a clean stop
    finally:
        child.kill()
        child.communicate()
