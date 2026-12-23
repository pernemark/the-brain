"""``python -m brain.worker.reindex`` (M12-4 criteria 12 and 13): the command in a subprocess and
in-process, against real PostgreSQL. Synthetic data only; no secret value, title, path, text or
principal may reach its output."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest

from brain.search import index_locks
from brain.testing import services
from brain.testing.postgres import temporary_database
from brain.worker import reindex
from tests.search.support import Connections
from tests.worker.support import password_of
from tests.worker.test_main import worker_env

pytestmark = pytest.mark.anyio
CANARY = "LEAK-CANARY"
WAIT = 60.0


@dataclass
class Command:
    database: str
    directory: Path
    connect: Connections

    async def run(self, *arguments: str, **variables: str) -> tuple[int, str, str]:
        def process() -> tuple[int, str, str]:
            done = subprocess.run(
                [sys.executable, "-m", "brain.worker.reindex", *arguments],
                cwd=self.directory,
                env=worker_env(self.database, self.directory, **variables),
                capture_output=True,
                text=True,
                timeout=WAIT,
            )
            for secret in (password_of(self.database), CANARY):
                assert not secret or secret not in done.stdout + done.stderr
            return done.returncode, done.stdout, done.stderr

        return await asyncio.to_thread(process)

    async def source(self, name: str, *, enabled: bool = True, removed: bool = False) -> UUID:
        async with self.connect() as conn:
            row = await (
                await conn.execute(
                    "INSERT INTO sources (name, connector_type, enabled, removed_at, config) "
                    "VALUES (%s, 'fake', %s, CASE WHEN %s THEN now() END, '{}') RETURNING id",
                    (name, enabled and not removed, removed),
                )
            ).fetchone()
        assert row is not None
        return UUID(str(row[0]))

    async def jobs(self) -> list[tuple[str, str]]:
        async with self.connect() as conn:
            rows = await (
                await conn.execute("SELECT id, payload->>'source_id' FROM jobs ORDER BY id")
            ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]


@pytest.fixture
async def command(tmp_path: Path) -> AsyncIterator[Command]:
    with temporary_database(services.database_url()) as url:
        yield Command(url, tmp_path, Connections(url))


async def test_a_queued_reindex(command: Command) -> None:
    source = await command.source("docs")
    code, out, _ = await command.run("--source", "docs")
    ((job, payload_source),) = await command.jobs()
    assert (code, payload_source) == (0, str(source))
    assert out == f"source: docs\nsource_id: {source}\njob_id: {job}\n"


async def test_json(command: Command) -> None:
    source = await command.source("docs")
    code, out, _ = await command.run("--source", "docs", "--json")
    ((job, _),) = await command.jobs()
    assert code == 0
    assert json.loads(out) == {"source": "docs", "source_id": str(source), "job_id": job}


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("nothing", "unknown source"),
        ("off", "the source is disabled"),
        ("gone", "the source is disabled"),
    ],
)
async def test_refused(command: Command, name: str, text: str) -> None:
    await command.source("off", enabled=False)
    await command.source("gone", removed=True)
    code, out, _ = await command.run("--source", name)
    assert (code, out) == (3, f"refused: {text}\n")
    code, out, _ = await command.run("--source", name, "--json")
    assert (code, json.loads(out)) == (3, {"refused": text})
    assert await command.jobs() == []


async def test_refused_during_a_rebuild(command: Command) -> None:
    await command.source("docs")
    async with command.connect() as holder, index_locks.index_lock(holder, 5):
        code, out, _ = await command.run("--source", "docs")
    assert (code, out) == (3, "refused: the index is being rebuilt\n")
    assert await command.jobs() == []


async def test_another_error_shows_the_class_only(command: Command) -> None:
    code, out, err = await command.run("--source", "docs", BRAIN_DATABASE_PORT="1")
    assert (code, out) == (1, "")
    assert err.strip().splitlines()[-1] == "reindex: OperationalError"


async def test_a_settings_error_shows_no_value(command: Command) -> None:
    code, out, err = await command.run("--source", "docs", BRAIN_SEARCH_INDEX=f"{CANARY}-VALUE")
    assert (code, out) == (2, "")
    assert "search_index" in err


@pytest.mark.parametrize(
    "arguments", [(), ("--source",), ("--source", "a", "--unknown"), ("--sour", "a")]
)
def test_usage_errors(arguments: tuple[str, ...]) -> None:
    with pytest.raises(SystemExit) as raised:
        reindex.main(list(arguments))
    assert raised.value.code == 2


async def test_nothing_of_the_catalog_reaches_the_output(command: Command) -> None:
    source = await command.source("docs")
    async with command.connect() as conn:
        await conn.execute(
            "INSERT INTO assets (source_id, external_id, path, title) VALUES (%s, %s, %s, %s)",
            (source, f"{CANARY}-id", f"{CANARY}-path", f"{CANARY} title"),
        )
    code, _, _ = await command.run("--source", "docs", BRAIN_LOG_LEVEL="DEBUG")
    assert code == 0


def test_a_name_stays_on_one_line() -> None:
    assert reindex._printable("a\nb\x1b[2Jé") == "a\\nb\\x1b[2Jé"
