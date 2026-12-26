"""``python -m brain.worker.onboard disable NAME``, the emergency stop (``docs/work/M13-35.md``
criteria 1 to 6): processes of their own as ``brain_operator``, and real PostgreSQL.

Whether a source is on is read back from its row, over a connection of the test's own, and never
taken from an exit code or a printed line. Synthetic data only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any
from uuid import UUID

import psycopg
import pytest

import brain
from brain.core import scheduler
from brain.core.catalog import source_removal, sources
from brain.operations.database_grants_policy import Role
from brain.permissions import evaluator
from brain.permissions.permission_policy import Freshness
from brain.worker import onboard
from tests.operations.database_role_support import (
    RoleSet,
    command_environment,
    granted_database,
    role_set,
)
from tests.operations.parity_support import NO_ACTION, runnable
from tests.permissions.support import grant, new_asset, scope, user
from tests.worker import console_process
from tests.worker.console_process import API, LIMIT, REPO, Site, until

COMMAND = ("-m", "brain.worker.onboard", "disable")
# The command with another time until it says that it waits.
PATIENT = (
    "-c",
    "import sys; from brain.worker import onboard; "
    "onboard.WAITING_SECONDS = float(sys.argv.pop(1)); raise SystemExit(onboard.main())",
)
TYPE = "synthetic"
FAILED = "onboard: the command failed\n"
WAITING = (
    "onboard: still waiting, the source is not switched off yet. "
    "If it stays so, restart the console.\n"
)
WRONG = "This module is not a command, and nothing was done. Use: python -m brain.worker.onboard\n"
DIGITS = "7" * 5000
Row = tuple[Any, ...]


class Station:
    """A database with one source, and the processes that a person starts beside it."""

    def __init__(self, url: str, roles: RoleSet, tmp: Path) -> None:
        self.url, self.roles, self.tmp = url, roles, tmp
        self.env = command_environment(roles.url(url, Role.OPERATOR), tmp / "secrets")

    def sql(self, query: str, *params: object) -> list[Row]:
        """As the owner, over a connection of its own."""
        with psycopg.connect(self.url, autocommit=True) as conn:
            cursor = conn.execute(query.encode(), params)
            return [] if cursor.description is None else [tuple(r) for r in cursor.fetchall()]

    def add(self, name: str = "wiki", config: str = "{}", **more: Any) -> UUID:
        fields = {"name": name, "connector_type": TYPE, "config": config, "enabled": True, **more}
        ((found,),) = self.sql(
            f"INSERT INTO sources ({', '.join(fields)}) "
            f"VALUES ({', '.join(['%s'] * len(fields))}) RETURNING id",
            *fields.values(),
        )
        return UUID(str(found))

    def is_on(self, source_id: UUID) -> bool:
        ((found,),) = self.sql("SELECT enabled FROM sources WHERE id = %s", source_id)
        assert type(found) is bool
        return found

    def rows(self) -> list[Row]:
        """Every source with every column, as text: also what Python cannot read."""
        return self.sql("SELECT s::text FROM sources s ORDER BY id")

    def updated(self, source_id: UUID) -> datetime:
        ((found,),) = self.sql("SELECT updated_at FROM sources WHERE id = %s", source_id)
        assert isinstance(found, datetime)
        return found

    @contextlib.contextmanager
    def start(
        self, *argv: str, stderr: int | IO[str] = subprocess.PIPE, **env: str
    ) -> Iterator[subprocess.Popen[str]]:
        """The process, killed at the end when it still runs: one that waits would wait for ever.
        It takes Ctrl+C also when these tests do not: what a shell starts in the background ignores
        SIGINT, and its children with it."""
        with subprocess.Popen(
            [sys.executable, *argv],
            cwd=REPO,
            env={**self.env, **env},
            stdout=subprocess.PIPE,
            stderr=stderr,
            text=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        ) as process:
            try:
                yield process
            finally:
                if process.poll() is None:
                    process.kill()

    def run(self, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
        with self.start(*argv, stderr=subprocess.PIPE, **env) as process:
            out, err = process.communicate(timeout=2 * LIMIT)
        assert self.roles.password not in out + err
        assert "Traceback" not in err
        return subprocess.CompletedProcess(argv, process.returncode, out, err)

    def ok(self, name: str) -> dict[str, Any]:
        found = self.run(*COMMAND, name, "--json")
        assert found.returncode == 0, found
        (line,) = found.stdout.splitlines()
        shown = json.loads(line)
        assert isinstance(shown, dict)
        return shown

    @contextlib.contextmanager
    def held(self, source_id: UUID) -> Iterator[psycopg.Connection[Any]]:
        """The source's row in another transaction, as in a write of a console that stands still;
        until the block ends, unless the block ends the transaction."""
        with psycopg.connect(self.url) as conn:
            conn.execute(
                "UPDATE sources SET schedule = '0 * * * *' WHERE id = %s RETURNING 1", (source_id,)
            )
            yield conn
            conn.rollback()

    def sessions(self) -> list[Row]:
        """What the command's sessions wait for."""
        return self.sql(
            "SELECT wait_event_type, pid FROM pg_stat_activity WHERE usename = %s",
            self.roles.user(Role.OPERATOR),
        )

    def waits(self, process: subprocess.Popen[str]) -> int:
        """Until the command stands at the lock; the server's process of its session."""

        def waiting() -> int | None:
            assert process.poll() is None, process.communicate()
            return next((int(pid) for kind, pid in self.sessions() if kind == "Lock"), None)

        return int(until(waiting))


@pytest.fixture
def station(tmp_path: Path) -> Iterator[Station]:
    with role_set() as roles, granted_database(roles) as url:
        yield Station(url, roles, tmp_path)


def audited(text: str) -> list[dict[str, Any]]:
    """The records of a change in what a process logged, without their time."""
    records = [json.loads(line) for line in text.splitlines() if line.startswith("{")]
    return [
        {key: value for key, value in record.items() if key != "ts"}
        for record in records
        if str(record["msg"]).startswith("source ")
    ]


def record_of(source_id: object) -> dict[str, Any]:
    return {
        "level": "INFO",
        "logger": "brain.operations.onboard",
        "msg": "source disabled",
        "source_id": str(source_id),
        "connector_type": TYPE,
    }


# --- criterion 1 and 5: the source is off, and it is said and recorded once -----------------------


def test_the_source_is_off_when_the_command_ends_with_0(station: Station) -> None:
    source_id, other = station.add(), station.add("other")
    before = station.updated(source_id)
    first = station.run(*COMMAND, "wiki")
    assert not station.is_on(source_id)
    assert station.updated(source_id) > before
    assert station.is_on(other)
    said = f"source_id: {source_id}\nname: wiki\nenabled: false\nchanged: "
    assert (first.returncode, first.stdout) == (0, said + "true\n")
    assert audited(first.stderr) == [record_of(source_id)]

    rows = station.rows()
    second = station.run(*COMMAND, "wiki")
    assert station.rows() == rows
    assert (second.returncode, second.stdout) == (0, said + "false\n")
    assert audited(second.stderr) == []


def test_json_has_the_same_four_keys(station: Station) -> None:
    source_id = station.add()
    fields = {"source_id": str(source_id), "name": "wiki", "enabled": False}
    assert station.ok("wiki") == {**fields, "changed": True}
    assert not station.is_on(source_id)
    assert station.ok("wiki") == {**fields, "changed": False}
    assert not station.is_on(source_id)


# --- criterion 2: whatever its settings are -------------------------------------------------------


@pytest.mark.parametrize(
    "config",
    ['{"password": "synthetic"}', f'{{"n": {DIGITS}}}'],
    ids=["refused by the catalog", "not to be read"],
)
def test_settings_that_cannot_be_read(station: Station, config: str) -> None:
    source_id = station.add(config=config)
    if DIGITS in config:

        async def read() -> None:
            async with await psycopg.AsyncConnection.connect(station.url) as conn:
                await sources.get_by_name(conn, "wiki")

        with pytest.raises(ValueError, match="integer string conversion"):  # it really cannot
            asyncio.run(read())
    found = station.run(*COMMAND, "wiki")
    assert not station.is_on(source_id)
    assert found.returncode == 0, found
    assert found.stdout.endswith("\nchanged: true\n")
    assert DIGITS[:20] not in found.stdout + found.stderr


def test_a_draft_and_an_outdated_approval(station: Station) -> None:
    draft = station.add("draft", unconfirmed=True)
    station.add("draft that is off", unconfirmed=True, enabled=False)
    outdated = station.add("outdated", '{"token_ref": "a_token"}')
    station.sql(
        "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
        "VALUES (%s, %s, %s)",
        outdated,
        "0" * 64,
        ["a_token"],
    )
    for name, source_id in (("draft", draft), ("outdated", outdated)):
        assert station.ok(name)["changed"] is True
        assert not station.is_on(source_id)
    rows = station.rows()
    assert station.ok("draft that is off")["changed"] is False
    assert station.rows() == rows


# --- criterion 3: refused, and the module that is no command --------------------------------------


def test_a_name_that_is_not_that_of_a_live_source_is_refused(station: Station) -> None:
    station.add()
    station.add("only here ")  # a name can end with a blank

    async def remove(source_id: UUID) -> None:
        async with await psycopg.AsyncConnection.connect(station.url, autocommit=True) as conn:
            assert await source_removal.remove(conn, source_id)

    asyncio.run(remove(station.add("gone")))
    rows = station.rows()
    for name, code in (
        *((each, "not_found") for each in ("canary", "wiki ", "Wiki", "only here")),
        ("gone", "removed"),
    ):
        found = station.run(*COMMAND, name, "--json")
        assert station.rows() == rows, name
        assert found.returncode == 3, (name, found)
        assert json.loads(found.stdout)["code"] == code, name
        assert audited(found.stderr) == []
    for argv in ((), ("wiki", "canary"), ("wiki", "--help")):
        found = station.run(*COMMAND, *argv)
        assert station.rows() == rows, argv
        assert (found.returncode, found.stdout) == (2, ""), (argv, found)
        assert "canary" not in found.stderr


def test_a_name_that_looks_like_an_option(station: Station) -> None:
    """A client may choose such a name: 0 for the help would look like a source that was stopped."""
    for name in ("-h", "--help", "--json"):
        source_id = station.add(name)
        rows = station.rows()
        found = station.run(*COMMAND, name)
        assert station.rows() == rows, name
        assert station.is_on(source_id)
        assert (found.returncode, found.stdout) == (2, ""), (name, found)
        found = station.run(*COMMAND, "--json", "--", name)
        assert not station.is_on(source_id), name
        assert (found.returncode, json.loads(found.stdout)["changed"]) == (0, True), name


def test_the_module_of_the_same_name_does_nothing_and_says_so(station: Station) -> None:
    source_id = station.add()
    rows = station.rows()
    with socket.socket() as server:  # a database that would see a connection
        server.bind(("127.0.0.1", 0))
        server.listen()
        server.setblocking(False)
        away = {"BRAIN_DATABASE_PORT": str(server.getsockname()[1])}
        broken = {"BRAIN_DATABASE_PORT": "canary", "BRAIN_SECRETS_DIR": "/canary"}
        stop = ("disable", "wiki")
        typed = (stop, ("disable", "canary", "--json"), (), ("--help",))
        for argv, env in (
            *((each, {}) for each in typed),
            *((stop, each) for each in (away, broken)),
        ):
            found = station.run("-m", "brain.operations.onboard", *argv, **env)
            assert (found.returncode, found.stdout, found.stderr) == (2, "", WRONG), argv
        with pytest.raises(BlockingIOError):
            server.accept()
    station.env = {key: value for key, value in station.env.items() if "BRAIN_" not in key}
    found = station.run("-m", "brain.operations.onboard", *stop)
    assert (found.returncode, found.stdout, found.stderr) == (2, "", WRONG)
    assert station.rows() == rows
    assert station.is_on(source_id)


def test_no_module_beside_a_command_of_the_worker_looks_like_success(station: Station) -> None:
    """The next one too: a namesake in ``brain.operations`` of a command in ``brain.worker`` is a
    command as well, or ends as ``brain.operations.onboard`` does."""
    root = Path(brain.__file__).parent
    commands = {name for name, _, _ in runnable(root)}
    twins = {
        twin
        for name in commands
        if name.startswith("brain.worker.")
        and (twin := name.replace("brain.worker.", "brain.operations.", 1))
        and (path := root.joinpath(*twin.split(".")[1:]))
        and (path.with_suffix(".py").exists() or path.is_dir())
    }
    assert "brain.operations.onboard" in twins
    assert twins <= commands
    for twin in twins & NO_ACTION:
        found = station.run("-m", twin)
        assert (found.returncode, found.stdout, found.stderr) == (2, "", WRONG), twin


# --- criterion 4: an error is no success ----------------------------------------------------------


def failed(found: subprocess.CompletedProcess[str]) -> bool:
    return (found.returncode, found.stdout) == (1, "") and found.stderr.endswith(FAILED)


def test_the_database_away(station: Station) -> None:
    source_id = station.add()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))  # nobody listens
        found = station.run(*COMMAND, "wiki", BRAIN_DATABASE_PORT=str(free.getsockname()[1]))
    assert station.is_on(source_id)
    assert failed(found), found


def test_a_connection_that_is_lost_while_it_waits(station: Station) -> None:
    source_id = station.add()
    with station.held(source_id), station.start(*COMMAND, "wiki") as process:
        station.sql("SELECT pg_terminate_backend(%s)", station.waits(process))
        out, err = process.communicate(timeout=LIMIT)
    assert station.is_on(source_id)
    assert failed(subprocess.CompletedProcess((), process.returncode, out, err)), err


def test_a_commit_that_fails(station: Station) -> None:
    """The ``UPDATE`` is done and the ``COMMIT`` is refused."""
    source_id = station.add()
    station.sql(
        "CREATE FUNCTION refuse() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'canary'; END $$"
    )
    station.sql(
        "CREATE CONSTRAINT TRIGGER refused AFTER UPDATE ON sources "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION refuse()"
    )
    rows = station.rows()
    found = station.run(*COMMAND, "wiki")
    assert station.rows() == rows
    assert station.is_on(source_id)
    assert failed(found), found
    assert "canary" not in found.stderr
    assert audited(found.stderr) == []


# --- criterion 5: what it ends --------------------------------------------------------------------


@pytest.mark.anyio
async def test_it_gets_no_further_job_and_no_reader_finds_it(station: Station) -> None:
    source_id = await asyncio.to_thread(station.add, schedule="* * * * *")
    freshness = Freshness(86_400)
    async with await psycopg.AsyncConnection.connect(station.url, autocommit=True) as conn:
        asset = await new_asset(conn, source_id)
        await grant(conn, asset, ["public"])

        async def seen() -> str:
            decision = await evaluator.decide(
                conn, user(), scope(source_id), asset, freshness=freshness
            )
            return decision.reason

        async def due(year: int) -> list[UUID]:
            jobs = await scheduler.tick(conn, datetime(year, 6, 1, 12, 0, tzinfo=UTC), freshness)
            return [job.source_id for job in jobs]

        assert (await seen(), await due(2030)) == ("visible", [source_id])
        await conn.execute("DELETE FROM jobs")  # else it would hold the next one back
        assert (await asyncio.to_thread(station.ok, "wiki"))["changed"] is True
        assert (await seen(), await due(2031)) == ("out_of_scope", [])
        assert await (await conn.execute("SELECT 1 FROM jobs")).fetchall() == []


# --- criterion 6: beside a console, and while the row is held -------------------------------------


def test_beside_a_console_whose_event_loop_is_held(station: Station) -> None:
    source_id, other = station.add(), station.add("other")
    site = Site(station.url, station.tmp, station.roles.url(station.url, Role.CONSOLE))
    site.identity()
    with console_process.started(site, "routes") as console:
        assert console.send("GET", "/healthz").status_code == 200
        held = console.later("GET", "/loop")
        console.heard("loop")
        asked = console.later("GET", "/healthz")
        found = station.run(*COMMAND, "wiki")
        assert not station.is_on(source_id)
        assert (found.returncode, found.stdout.count("changed: true")) == (0, 1)
        assert not asked.done()  # the console still answers nobody
        assert not held.done()
        console.go()
        assert asked.result(LIMIT).status_code == 200
        # The console's own switch leaves the same record.
        answer = console.send("POST", f"{API}/{other}/disable", {})
        assert answer.status_code == 200
        assert not station.is_on(other)
        (record,) = audited("".join(console.lines))
        assert record.pop("request_id")
        assert record == record_of(other)
        assert audited(found.stderr) == [record_of(source_id)]


def finished(process: subprocess.Popen[str]) -> tuple[int, str, str]:
    out, err = process.communicate(timeout=2 * LIMIT)
    return process.returncode, out, err


def test_it_waits_for_the_row_and_says_so_once(station: Station) -> None:
    source_id = station.add()
    said = station.tmp / "stderr"
    with (
        said.open("w") as into,
        station.held(source_id) as holder,
        station.start(*PATIENT, "0.2", "disable", "wiki", stderr=into) as process,
    ):
        station.waits(process)
        until(lambda: WAITING in said.read_text())
        time.sleep(1)  # room for a second one: too short a wait would only see less
        station.waits(process)  # it goes on waiting
        assert station.is_on(source_id)
        holder.rollback()
        code, out, _ = finished(process)
    assert not station.is_on(source_id)
    assert (code, out.count("changed: true"), said.read_text().count(WAITING)) == (0, 1, 1)
    assert "waiting" not in out


def test_one_that_ends_sooner_does_not_say_that_it_waits(station: Station) -> None:
    source_id = station.add()
    with (
        station.held(source_id) as holder,
        station.start(*PATIENT, "600", "disable", "wiki") as process,
    ):
        station.waits(process)
        holder.rollback()
        code, out, err = finished(process)
    assert not station.is_on(source_id)
    assert (code, out.count("changed: true"), WAITING in err) == (0, 1, False)


def test_no_other_command_says_that_a_source_is_not_off_yet(station: Station) -> None:
    """A dry run may take minutes and stops nothing. Without any wait ``disable`` does say it."""
    station.add()
    for command, said in (("show", 0), ("disable", 1)):
        found = station.run(*PATIENT, "0", command, "wiki")
        assert (found.returncode, found.stderr.count(WAITING)) == (0, said), command


def test_an_interrupt_while_it_waits(station: Station) -> None:
    source_id = station.add()
    rows = station.rows()
    with station.held(source_id), station.start(*COMMAND, "wiki") as process:
        station.waits(process)
        process.send_signal(signal.SIGINT)
        code, out, err = finished(process)
    until(lambda: not station.sessions())  # nothing of it is left that could still write
    assert station.rows() == rows
    assert station.is_on(source_id)
    assert (code, out) == (1, "")
    assert err.endswith(FAILED)


def test_the_time_and_the_text() -> None:
    assert (onboard.WAITING_SECONDS, onboard.WAITING_TEXT + "\n") == (10.0, WAITING)
