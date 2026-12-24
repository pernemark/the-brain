"""``python -m brain.operations.purge`` as a process (M12-6 criterion 19), on real PostgreSQL, S3
and OpenSearch. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import sys
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain.core import content_purge
from brain.core.catalog.purge import CLASSES
from brain.core.db import connection_kwargs
from brain.core.job_types import utc_now
from brain.operations import purge
from brain.operations.purge_run import Purge
from tests.operations.purge_support import CANARY, PurgeWorld, clear_environment, purge_world
from tests.operations.test_purge import A_ONE, OTHER, cut, filled

pytestmark = pytest.mark.anyio

COUNTS = [
    "indexes",
    *CLASSES,
    "collections",
    "relationships",
    "repositories",
    "waiting",
    "mirrors",
    "records",
    "blobs",
]
DUE = list(CLASSES)


@pytest.fixture
async def world(db_url: str, tmp_path: Path) -> AsyncIterator[PurgeWorld]:
    async with purge_world(db_url, tmp_path) as made:
        yield made


async def command(
    world: PurgeWorld, *arguments: str, **changed: str | None
) -> tuple[int, str, str]:
    """The exit code, stdout and stderr. The process has the world's settings and no others."""
    own = {k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")}
    values = {**own, **world.environment(), **changed}
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "brain.operations.purge",
        *arguments,
        env={name: value for name, value in values.items() if value is not None},
        cwd="/",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 120)
    assert process.returncode is not None
    return process.returncode, out.decode(), err.decode()


def counts(text: str, prefix: str = "") -> dict[str, int]:
    pairs = [line.removeprefix(prefix).split(": ") for line in text.splitlines()]
    return {name: int(value) for name, value in pairs}


async def due(world: PurgeWorld) -> None:
    """One item of each class, with canaries in every text field and in a source's name."""
    await filled(world, canary=A_ONE)
    world.put_canary("gone")
    world.put(OTHER, f"# {CANARY}\n\nBody {CANARY}.\n", other=True)
    await world.hold.rig.sync()
    await world.hold.other.sync()
    await world.settle()
    await cut(world, "deleted", "gone")
    await cut(world, "retired", A_ONE)
    await world.remove_source(other=True)
    await world.rows("UPDATE sources SET name = %s WHERE id = %s", CANARY, world.source())
    await world.expire()


async def test_a_dry_run_then_a_run_as_text(world: PurgeWorld) -> None:
    await due(world)
    before = await world.everything()
    code, planned, log = await command(world, "--dry-run")
    assert code == 0
    assert await world.everything() == before
    assert list(counts(planned, "due ")) == DUE
    assert all(line.startswith("due ") for line in planned.splitlines())
    assert CANARY not in planned + log

    code, done, log = await command(world)
    assert code == 0
    found = counts(done)
    assert list(found) == COUNTS
    assert {name: found[name] for name in DUE} == counts(planned, "due ")
    assert all(found[name] > 0 for name in CLASSES)
    assert CANARY not in done + log
    for event in ("purge_started", "purge_source", "purge_finished"):
        assert event in log
    assert await world.traces() == ["sources.name"]  # set above, and the operator's own word


async def test_json(world: PurgeWorld) -> None:
    await due(world)
    code, planned, _ = await command(world, "--dry-run", "--json")
    plan = json.loads(planned)
    assert (code, plan.pop("dry_run"), plan.pop("stopped")) == (0, True, [])
    code, text, log = await command(world, "--json")
    assert text.count("\n") == 1
    done = json.loads(text)
    assert (code, done.pop("dry_run"), done.pop("stopped")) == (0, False, [])
    assert {name: done[name] for name in plan} == plan
    assert CANARY not in text + log


@pytest.mark.parametrize("as_json", [False, True])
async def test_a_failed_step_has_no_text_of_its_error(world: PurgeWorld, as_json: bool) -> None:
    await due(world)
    await world.rows(
        "CREATE FUNCTION fails() RETURNS trigger LANGUAGE plpgsql AS "
        f"$$ BEGIN RAISE EXCEPTION '{CANARY}'; END $$"
    )
    await world.rows(
        "CREATE TRIGGER fails BEFORE DELETE ON asset_revisions EXECUTE FUNCTION fails()"
    )
    code, out, log = await command(world, *(["--json"] if as_json else []))
    assert code == 1
    if as_json:
        stopped = json.loads(out)["stopped"]
        assert {(one["step"], one["state"], one["error_type"]) for one in stopped} == {
            ("items", "failed", "RaiseException")
        }
        assert {one["source_id"] for one in stopped} == {
            str(world.source()),
            str(world.source(other=True)),
        }
    else:
        assert f"failed: items source {world.source()} (RaiseException)" in out.splitlines()
    assert "purge_step_stopped" in log
    assert CANARY not in out + log


async def test_a_database_that_is_down(world: PurgeWorld) -> None:
    code, out, log = await command(world, BRAIN_DATABASE_HOST="127.0.0.1", BRAIN_DATABASE_PORT="9")
    assert (code, out) == (1, "")
    assert "purge: OperationalError" in log.splitlines()


async def test_usage(world: PurgeWorld) -> None:
    for wrong in ("--dry", "--force", "extra"):
        code, out, log = await command(world, wrong)
        assert (code, out) == (2, "")
        assert "usage: python -m brain.operations.purge" in log


async def test_a_settings_error_shows_no_value(world: PurgeWorld) -> None:
    code, out, log = await command(world, BRAIN_PURGE_RETENTION_SECONDS=CANARY)
    assert (code, out) == (2, "")
    assert log.splitlines()[0] == "purge: invalid settings"
    assert "purge_retention_seconds" in log
    assert CANARY not in log


async def test_no_policy(world: PurgeWorld) -> None:
    code, out, _ = await command(world, BRAIN_PURGE_RETENTION_SECONDS=None)
    assert (code, out) == (3, "refused: no retention policy\n")
    code, out, _ = await command(world, "--json", BRAIN_PURGE_RETENTION_SECONDS=None)
    assert (code, json.loads(out)) == (3, {"refused": "no retention policy"})


async def test_two_at_once(world: PurgeWorld) -> None:
    """The second is refused, and a dry run is not; the lock goes with the first."""
    await due(world)
    assert (
        int.from_bytes(hashlib.sha256(b"brain-purge\x00").digest()[:8], "big", signed=True)
        == purge.RUN_LOCK
    )
    async with await world.hold.connect() as conn:
        await conn.execute("BEGIN")
        await conn.execute("LOCK TABLE sync_checkpoints IN ACCESS EXCLUSIVE MODE")
        first = asyncio.create_task(command(world))
        held = "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s"
        while not await world.rows(held, world.fields["database_name"]):
            assert not first.done()
            await asyncio.sleep(0.05)
        code, out, _ = await command(world)
        assert (code, out) == (3, "refused: another purge is running\n")
        assert (await command(world, "--dry-run"))[0] == 0
        await conn.execute("COMMIT")
    assert (await first)[0] == 0
    assert (await command(world))[0] == 0


class Unreleasing(psycopg.AsyncConnection[Any]):
    """While ``refused`` holds True, the statement that gives the run lock back does not work;
    ``refused`` then holds the connection it was asked of."""

    refused: list[object]

    async def execute(self, query: Any, params: Any = None, **kwargs: Any) -> Any:
        release = "pg_advisory_unlock(" in str(query) and params == (purge.RUN_LOCK,)
        if release and self.refused == [True]:
            self.refused[:] = [self]
            raise psycopg.OperationalError(CANARY)
        return await super().execute(query, params, **kwargs)


@pytest.fixture
async def left_open(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[list[object]]:
    """Runs in this process leave their connections open: a session that has not ended yet.
    ``[True]`` in the list refuses the next release of the run lock."""
    made: list[psycopg.AsyncConnection[Any]] = []
    refused: list[object] = []

    def connections(settings: Any) -> Any:
        @contextlib.asynccontextmanager
        async def connect() -> AsyncIterator[Unreleasing]:
            conn = await Unreleasing.connect(**connection_kwargs(settings))
            conn.refused = refused
            made.append(conn)
            yield conn
            if not conn.closed:
                await conn.commit()

        return connect

    monkeypatch.setattr(purge, "connections", connections)
    yield refused
    for conn in made:
        await conn.close()


@pytest.mark.parametrize("ending", ["done", "a failed step", "raised"])
async def test_a_run_gives_its_lock_back(
    world: PurgeWorld, left_open: list[object], monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    async def fails(*_: object) -> int:
        raise RuntimeError(CANARY)

    with monkeypatch.context() as patched:
        if ending == "a failed step":
            patched.setattr(content_purge, "purge_blobs", fails)
            assert [p.step for p in (await world.purge()).problems] == ["blobs"]
        elif ending == "raised":
            patched.setattr(Purge, "run", fails)
            with pytest.raises(RuntimeError):
                await world.purge()
        else:
            await world.clean()
    await world.clean()  # not refused


async def test_a_cancelled_run_gives_its_lock_back(
    world: PurgeWorld, left_open: list[object]
) -> None:
    """Cancelled at its record, with a statement of the locked connection under way."""
    held = "SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = %s"
    async with await world.hold.connect() as conn:
        await conn.execute("BEGIN")
        await conn.execute("LOCK TABLE purge_record IN EXCLUSIVE MODE")
        first = asyncio.create_task(world.purge())
        async with asyncio.timeout(60):
            while not await world.rows(held, world.fields["database_name"]):
                assert not first.done()
                await asyncio.sleep(0.05)
        with pytest.raises(purge.Refused):  # while a run is at work
            await world.purge()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        await conn.execute("COMMIT")
    await world.clean()


async def test_a_release_that_does_not_work_closes_the_connection(
    world: PurgeWorld, left_open: list[object]
) -> None:
    left_open.append(True)
    await world.clean()  # the outcome stays what it was
    (locked,) = left_open
    assert isinstance(locked, psycopg.AsyncConnection)  # the release was tried
    assert locked.closed


async def test_the_clocks_disagree(
    world: PurgeWorld, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """In this process: a process's clock is not a setting."""
    await due(world)
    clear_environment(monkeypatch, world)
    before = await world.everything()

    def run(*given: str) -> int:
        return purge.main(given, clock=lambda: utc_now() + timedelta(days=31))

    for flags in ((), ("--dry-run",)):
        assert await asyncio.to_thread(run, *flags) == 3
        assert capsys.readouterr().out == "refused: the clocks disagree\n"
    assert await world.everything() == before
