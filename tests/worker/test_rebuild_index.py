"""``python -m brain.worker.rebuild_index`` (M08-9 criteria 13 and 14): the command in a
subprocess and in-process, against real PostgreSQL and OpenSearch. Synthetic data only; no
secret value, title, path, body, principal or response content may reach its output."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.config import Settings
from brain.core import db
from brain.search import index_locks, index_rebuild
from brain.search.opensearch_client import OpenSearchClient
from brain.testing import services
from brain.testing.postgres import temporary_database
from brain.worker import rebuild_index
from tests.search.support import World, lines
from tests.worker.support import password_of
from tests.worker.test_main import worker_env

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY-TEXT"
WAIT = 60.0


@dataclass
class Command:
    world: World
    database: str
    directory: Path

    def environment(self, **variables: str) -> dict[str, str]:
        search = {
            "BRAIN_SEARCH_URL": self.world.url,
            "BRAIN_SEARCH_INDEX": self.world.alias,
            "BRAIN_SEARCH_INDEX_REPLICAS": "0",
            "BRAIN_SEARCH_TIMEOUT_SECONDS": "5",
            "BRAIN_LOG_LEVEL": "INFO",
        }
        return worker_env(self.database, self.directory, **(search | variables))

    def start(self, *arguments: str, **variables: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "brain.worker.rebuild_index", *arguments],
            cwd=self.directory,
            env=self.environment(**variables),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def finish(self, process: subprocess.Popen[str]) -> tuple[int, str, str]:
        out, err = process.communicate(timeout=WAIT)
        for secret in (password_of(self.database), "LEAK-CANARY"):
            assert not secret or secret not in out + err
        return process.returncode, out, err

    async def run(self, *arguments: str, **variables: str) -> tuple[int, str, str]:
        return await asyncio.to_thread(self.finish, self.start(*arguments, **variables))


@pytest.fixture
async def command(tmp_path: Path) -> AsyncIterator[Command]:
    with temporary_database(services.database_url()) as url:
        world = World(url)
        try:
            yield Command(world, url, tmp_path)
        finally:
            await world.drop_indexes()


async def _catalog(world: World) -> None:
    """A source whose documents need no content read."""
    source = await world.source()
    await world.add(source, f"{CANARY}-path", title=f"{CANARY} title", link=None)
    await world.add(source, "b", link=None, principals=(f"github:user/{CANARY}",))
    await world.run(source)


def _line(out: str) -> str:
    """The report line, after the log events."""
    return out.strip().splitlines()[-1]


async def test_help(command: Command) -> None:
    code, out, _ = await command.run("--help")
    assert code == 0
    assert "rebuild" in out
    assert "check" in out


async def test_rebuild_and_check(command: Command) -> None:
    world = command.world
    await _catalog(world)
    old = await world.index()
    code, out, _ = await command.run("rebuild", "--grace-seconds", "0")
    new = await world.index()
    assert (code, new != old) == (0, True)
    assert _line(out) == f"rebuilt {new} (replaced: {old}): 1 sources, 2 items, 2 documents"
    events = [json.loads(line)["msg"] for line in out.splitlines()[:-1]]
    expected = ["index_rebuild_started", "index_rebuild_switched", "index_rebuild_finished"]
    assert [event for event in events if event.startswith("index_rebuild")] == expected

    await world.refresh()
    code, out, _ = await command.run("check")
    assert (code, _line(out)) == (0, f"ok {new} 2 documents")

    await world.call("POST", "/_aliases", {"actions": [{"remove": {"index": new, "alias": "*"}}]})
    code, out, _ = await command.run("check")
    assert code == 4
    assert _line(out) == "not ok no_index: no index behind the alias; run rebuild"


@pytest.mark.parametrize(
    "arguments",
    [
        (),
        ("other",),
        ("rebuild", "--unknown"),
        ("rebuild", "--grace-seconds", "3601"),
        ("rebuild", "--grace-seconds", "-1"),
        ("rebuild", "--lock-wait-seconds", "0"),
        ("rebuild", "--lock-wait-seconds", "86401"),
        ("rebuild", "--lock-wait-seconds", "1.5"),
    ],
)
def test_usage_errors(arguments: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit) as raised:
        rebuild_index.main(list(arguments))
    assert raised.value.code == 2


async def test_a_settings_error_prints_no_value(command: Command) -> None:
    code, out, err = await command.run("check", BRAIN_SEARCH_INDEX="LEAK-CANARY-VALUE")
    assert code == 2
    assert "search_index" in err
    assert out == ""


async def test_two_rebuilds_at_once(command: Command) -> None:
    world = command.world
    await _catalog(world)
    old = await world.index()
    async with world.connect() as holder, index_locks.shared_index_lock(holder):
        # The first one waits for the index lock, holding the rebuild lock.
        first = command.start("rebuild", "--grace-seconds", "0")
        for _ in range(600):
            waiting = await world.rows(
                "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
                "WHERE l.locktype = 'advisory' AND d.datname = current_database() "
                "AND NOT l.granted"
            )
            if waiting[0][0]:
                break
            await asyncio.sleep(0.05)
        code, _, err = await command.run("rebuild")
        assert (code, err.strip()) == (3, "rebuild_index: RebuildBusy")
        assert await world.indexes() == [old]
    code, _, _ = await asyncio.to_thread(command.finish, first)
    assert code == 0


async def test_the_index_kept_by_jobs_is_busy(command: Command) -> None:
    world = command.world
    await _catalog(world)
    async with world.connect() as holder, index_locks.shared_index_lock(holder):
        code, _, err = await command.run("rebuild", "--lock-wait-seconds", "1")
    assert (code, err.strip()) == (3, "rebuild_index: IndexBusy")


@pytest.mark.parametrize(("configured", "used"), [("1", 3), ("2", 3), ("7", 7)])
async def test_the_pool_holds_what_a_rebuild_needs(
    command: Command, monkeypatch: pytest.MonkeyPatch, configured: str, used: int
) -> None:
    await _catalog(command.world)
    for name, value in command.environment(BRAIN_DATABASE_POOL_MAX=configured).items():
        if name.startswith("BRAIN_"):
            monkeypatch.setenv(name, value)
    sizes: list[int] = []
    real = db.Database

    def recording(settings: Settings) -> db.Database:
        sizes.append(settings.database_pool_max)
        return real(settings)

    monkeypatch.setattr(db, "Database", recording)
    code = await asyncio.to_thread(rebuild_index.main, ["rebuild", "--grace-seconds", "0"])
    assert (code, sizes) == (0, [used])


# --- criterion 14: nothing of the content in errors, logs or output -----------------------------


@pytest.mark.parametrize("failure", [None, "rejected", "count"])
async def test_no_text_reaches_output_logs_or_errors(
    command: Command,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    failure: str | None,
) -> None:
    world = command.world
    source = await world.source()
    await world.add(
        source,
        f"{CANARY}-path",
        lines(f"{CANARY} body"),
        title=f"{CANARY} title",
        principals=(f"github:user/{CANARY}",),
    )
    await world.run(source)
    for name, value in command.environment(BRAIN_LOG_LEVEL="DEBUG").items():
        if name.startswith("BRAIN_"):
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(rebuild_index, "S3ContentStore", lambda settings, connect: world.store)
    raised: list[BaseException] = []

    class Faulty(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self.inner = httpx.AsyncHTTPTransport()

        async def aclose(self) -> None:
            await self.inner.aclose()

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if failure == "rejected" and request.url.path == "/_bulk":
                return httpx.Response(400, json={"error": {"type": "x", "reason": CANARY}})
            if failure == "count" and request.url.path.endswith("/_count"):
                return httpx.Response(200, json={"count": 9, "_shards": {"failed": 0}, "x": CANARY})
            return await self.inner.handle_async_request(request)

    monkeypatch.setattr(
        rebuild_index, "OpenSearchClient", lambda settings: OpenSearchClient(settings, Faulty())
    )
    real = index_rebuild.rebuild

    async def recording(*args: Any, **kwargs: Any) -> Any:
        try:
            return await real(*args, **kwargs)
        except Exception as error:
            raised.append(error)
            raise

    monkeypatch.setattr(index_rebuild, "rebuild", recording)
    caplog.set_level(logging.DEBUG)
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    try:
        code = await asyncio.to_thread(rebuild_index.main, ["rebuild", "--grace-seconds", "0"])
    finally:
        root.handlers[:], root.level = [*handlers], level
    shown = capsys.readouterr()
    logged = "".join(f"{r.getMessage()} {r.exc_text} {r.__dict__}" for r in caplog.records)
    texts = "".join(f"{error!r} {error} {error.__context__!r}" for error in raised)
    assert code == (0 if failure is None else 1)
    expected = {None: "", "rejected": "IndexRejected", "count": "RebuildIncomplete"}[failure]
    assert expected in shown.err
    assert bool(raised) == (failure is not None)
    assert logged
    for text in (shown.out, shown.err, logged, texts):
        assert CANARY not in text
