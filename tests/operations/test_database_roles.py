"""``python -m brain.operations.database_roles`` (M12-36 criteria 1, 2 and 7) on real PostgreSQL:
an exact result from a dirty start, objects that nobody named, and the command itself. The rights
that the check finds are in ``test_database_roles_check.py``. Synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain.core.migrate import LOCK_KEY
from brain.operations import database_roles
from brain.operations.database_grants_policy import Role
from brain.testing import services
from brain.testing.postgres import temporary_database, with_port
from tests.operations.database_role_support import (
    RoleSet,
    acl,
    command_environment,
    execute,
    granted_database,
    role_set,
)
from tests.operations.role_work import Place, denials, metrics_work
from tests.operations.test_database_roles_check import second_opinion

MODULE = "brain.operations.database_roles"
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
def raw(roles: RoleSet) -> Iterator[str]:
    """Migrated, and never applied to."""
    with temporary_database(services.database_url()) as url:
        yield url


@pytest.fixture
def ready(roles: RoleSet) -> Iterator[str]:
    with granted_database(roles) as url:
        yield url


def command(url: str, roles: RoleSet, tmp: Path, *argv: str) -> tuple[int, list[str], str]:
    """The exit code, the findings on stdout and stderr, of a process."""
    done = subprocess.run(
        [sys.executable, "-m", MODULE, *argv],
        cwd=REPO,
        env=command_environment(url, tmp),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert "Traceback" not in done.stderr
    assert roles.password not in done.stdout + done.stderr
    return done.returncode, done.stdout.splitlines(), done.stderr


# Each hand-made change, and what the check calls it.
CHANGES = {
    "GRANT CREATE ON SCHEMA public TO PUBLIC": "PUBLIC has CREATE on schema public",
    "GRANT USAGE ON SCHEMA public TO PUBLIC": "PUBLIC has USAGE on schema public",
    "GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO PUBLIC": "PUBLIC has EXECUTE on function",
    "GRANT DELETE ON sources TO {}": "{} has DELETE on table public.sources",
    "GRANT SELECT (config) ON sources TO {}": "{} has SELECT on table column public.sources.config",
    "GRANT SELECT ON coverage_counts TO {}": "{} has SELECT on view public.coverage_counts",
    "GRANT USAGE ON SEQUENCE asset_changes_seq_seq TO {}": "{} has USAGE on sequence public.",
    "GRANT EXECUTE ON FUNCTION permission_evidence_refuse_update() TO {}": "{} has EXECUTE on",
    "GRANT SELECT ON jobs TO {} WITH GRANT OPTION": "{} has SELECT with grant option on table",
    "GRANT CREATE ON SCHEMA public TO {}": "{} has CREATE on schema public",
    "ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC": "PUBLIC has SELECT on default acl",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO {}": "{} has ",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO PUBLIC": "PUBLIC has",
}


# --- 1: exact, from a dirty start -----------------------------------------------------------------


def test_exact_from_a_dirty_start(roles: RoleSet, raw: str) -> None:
    api = roles.role(Role.API)
    with psycopg.connect(raw, autocommit=True) as conn:
        for change in CHANGES:
            execute(conn, change, *([api] if "{}" in change else []))
        assert database_roles.execute("check", roles.prefix, conninfo=raw)
        assert database_roles.execute("apply", roles.prefix, conninfo=raw) == []
        assert database_roles.execute("check", roles.prefix, conninfo=raw) == []
        second_opinion(conn, roles)
        assert conn.execute("SELECT count(*) FROM pg_default_acl").fetchall() == [(0,)]
        conn.execute("CREATE TABLE made_later ()")  # what the default privileges would have given
        row = conn.execute("SELECT relacl FROM pg_class WHERE relname = 'made_later'").fetchone()
        assert row == (None,)
    with psycopg.connect(roles.url(raw, Role.API), autocommit=True) as conn:
        for statement in (
            "CREATE TABLE planted ()",
            "CREATE FUNCTION planted() RETURNS int LANGUAGE sql RETURN 1",
            "CREATE OR REPLACE FUNCTION secret_names_are_names(names text[]) RETURNS boolean "
            "LANGUAGE sql IMMUTABLE RETURN true",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement)


@pytest.mark.parametrize("change", CHANGES)
def test_check_names_each_change(roles: RoleSet, ready: str, change: str) -> None:
    api = roles.role(Role.API)
    with psycopg.connect(ready, autocommit=True) as conn:
        execute(conn, change, *([api] if "{}" in change else []))
        before = acl(conn)
        found = database_roles.execute("check", roles.prefix, conninfo=ready)
        assert found
        assert all(each.startswith(CHANGES[change].format(api)) for each in found), found
        assert acl(conn) == before
        assert database_roles.execute("apply", roles.prefix, conninfo=ready) == []
        assert acl(conn) != before


def test_a_dropped_column_gives_no_right(roles: RoleSet, ready: str) -> None:
    api, user = roles.role(Role.API), roles.user(Role.API)
    with psycopg.connect(ready, autocommit=True) as conn:

        def check() -> set[str]:
            return set(database_roles.execute("check", roles.prefix, conninfo=ready))

        for column in ("gone", "live"):
            execute(conn, "ALTER TABLE jobs ADD COLUMN {} int", column)
            for grantee in (api, user):
                execute(conn, "GRANT SELECT ({}) ON jobs TO {}", column, grantee)
            execute(conn, "GRANT SELECT ({}) ON jobs TO PUBLIC", column)
        both = check()
        conn.execute("ALTER TABLE jobs DROP COLUMN gone")
        left = conn.execute("SELECT attacl FROM pg_attribute WHERE attisdropped")
        assert [len(row[0]) for row in left if row[0]] == [3]  # the server keeps the list
        found = check()
        assert (len(both), len(found)) == (6, 3)
        assert found < both
        assert all("live" in each for each in found), found
        conn.execute("ALTER TABLE jobs DROP COLUMN live")
        assert check() == set()
        assert database_roles.execute("apply", roles.prefix, conninfo=ready) == []
        execute(conn, "GRANT SELECT ON jobs TO {}", api)
        assert check() == {f"{api} has SELECT on table public.jobs"}
        assert database_roles.execute("apply", roles.prefix, conninfo=ready) == []


def test_check_names_what_a_role_lacks(roles: RoleSet, ready: str) -> None:
    with psycopg.connect(ready, autocommit=True) as conn:
        execute(conn, "REVOKE SELECT (enabled) ON sources FROM {}", roles.role(Role.API))
        execute(conn, "REVOKE DELETE ON jobs FROM {}", roles.role(Role.WORKER))
        execute(conn, "REVOKE USAGE ON SCHEMA public FROM {}", roles.role(Role.PURGE))
    assert set(database_roles.execute("check", roles.prefix, conninfo=ready)) == {
        f"{roles.role(Role.API)} lacks SELECT (enabled) on table sources",
        f"{roles.role(Role.WORKER)} lacks DELETE on table jobs",
        f"{roles.role(Role.PURGE)} lacks USAGE on schema",
    }


# --- 2: complete ----------------------------------------------------------------------------------

VERSIONS = "search_index_writes_seq"
WRITERS = (Role.WORKER, Role.OPERATOR, Role.PURGE)
UNKNOWN = {
    "CREATE TABLE unheard ()": "table unheard",
    "CREATE VIEW unheard AS SELECT 1 AS one": "table unheard",
    "CREATE MATERIALIZED VIEW unheard AS SELECT 1 AS one": "table unheard",
    "CREATE SEQUENCE unheard": "sequence unheard",
    "CREATE FUNCTION unheard(int) RETURNS int LANGUAGE sql RETURN 1": "function unheard(integer)",
    "CREATE FUNCTION secret_names_are_names(text) RETURNS int LANGUAGE sql RETURN 1": (
        "function secret_names_are_names(text)"
    ),
}
ABSENT = {
    "DROP TABLE job_costs": "table job_costs",
    "DROP VIEW coverage_counts": "table coverage_counts",
    "ALTER TABLE asset_changes ALTER seq DROP IDENTITY": "sequence asset_changes_seq_seq",
    "DROP FUNCTION permission_evidence_refuse_update() CASCADE": (
        "function permission_evidence_refuse_update()"
    ),
}


@pytest.mark.parametrize("made", [*UNKNOWN, *ABSENT])
def test_an_object_on_one_side_only(roles: RoleSet, raw: str, made: str) -> None:
    with psycopg.connect(raw, autocommit=True) as conn:
        conn.execute(made.encode())
        before = acl(conn)
        for name in ("apply", "check"):
            (found,) = database_roles.execute(name, roles.prefix, conninfo=raw)
            assert (UNKNOWN | ABSENT)[made] in found
        assert acl(conn) == before


@pytest.mark.parametrize("role", Role)
def test_nobody_sets_the_versions_of_the_index_back(roles: RoleSet, raw: str, role: Role) -> None:
    """The next number only, and only for whoever writes documents (M12-75)."""
    assert database_roles.execute("apply", roles.prefix, conninfo=raw) == []
    allowed = {f"SELECT nextval('{VERSIONS}')"} if role in WRITERS else set()
    statements = (
        f"SELECT nextval('{VERSIONS}')",
        f"SELECT setval('{VERSIONS}', 1)",
        f"SELECT last_value FROM {VERSIONS}",
        f"ALTER SEQUENCE {VERSIONS} RESTART",
    )
    with psycopg.connect(raw, autocommit=True) as conn:
        execute(conn, "SET ROLE {}", roles.role(role))
        done = set()
        for statement in statements:
            with contextlib.suppress(psycopg.errors.InsufficientPrivilege):
                conn.execute(statement.encode())
                done.add(statement)
    assert done == allowed


# --- 7: the command -------------------------------------------------------------------------------


def test_the_process(roles: RoleSet, raw: str, tmp_path: Path) -> None:
    prefix = ("--prefix", roles.prefix)
    code, found, err = command(raw, roles, tmp_path, "check", *prefix)
    assert code == 3
    assert f"{roles.role(Role.API)} lacks USAGE on schema" in found
    assert err == f"database_roles: {len(found)} found, nothing changed\n"
    for _ in range(2):
        assert command(raw, roles, tmp_path, "apply", *prefix) == (0, ["applied"], "")
    assert command(raw, roles, tmp_path, "check", *prefix) == (0, ["no difference"], "")
    with psycopg.connect(raw, autocommit=True) as conn:
        execute(conn, 'CREATE TABLE "line\nbreak" ()')
        before = acl(conn)
        code, found, _ = command(raw, roles, tmp_path, "apply", *prefix)
        assert (code, len(found)) == (3, 1)
        assert "line\\nbreak" in found[0]
        assert acl(conn) == before


def test_a_missing_role_is_named(roles: RoleSet, raw: str, tmp_path: Path) -> None:
    for name in ("apply", "check"):
        code, found, _ = command(raw, roles, tmp_path, name, "--prefix", f"{roles.prefix}x")
        assert code == 3
        assert found == [f"the role {roles.prefix}x_{role} does not exist" for role in Role]


@pytest.mark.parametrize("prefix", ["", "Brain", "1b", "b-c", "b c", 'b"', "b" * 32, "brä", "b\n"])
def test_a_prefix_that_is_refused(
    prefix: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database_roles, "execute", lambda *_, **__: pytest.fail("ran"))
    with pytest.raises(SystemExit) as raised:
        database_roles.main(["apply", "--prefix", prefix])
    assert raised.value.code == 2
    capsys.readouterr()


def test_the_defaults_and_the_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    assert database_roles.parser().parse_args(["check"]).prefix == "brain"
    for argv in ([], ["grant"], ["apply", "--pre", "x"], ["check", "more"]):
        with pytest.raises(SystemExit) as raised:
            database_roles.main(argv)
        assert raised.value.code == 2


def test_a_failure_of_the_database_shows_its_class(
    roles: RoleSet, raw: str, tmp_path: Path
) -> None:
    other = with_port(raw, 1)
    assert command(other, roles, tmp_path, "check") == (
        *(1, []),
        "database_roles: database error (OperationalError)\n",
    )
    (tmp_path / "database_password").unlink()
    done = subprocess.run(
        [sys.executable, "-m", MODULE, "check"],
        env={"BRAIN_SECRETS_DIR": str(tmp_path), "BRAIN_LOG_LEVEL": "synthetic-value"},
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 2
    assert "synthetic-value" not in done.stderr


def test_an_older_server_is_refused(
    roles: RoleSet, raw: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(database_roles, "MINIMUM_SERVER", 10**9)
    for name in ("apply", "check"):
        with pytest.raises(database_roles.OldServer):
            database_roles.execute(name, roles.prefix, conninfo=raw)
    monkeypatch.setattr(database_roles, "Settings", lambda: None)
    monkeypatch.setattr(database_roles, "connection_kwargs", lambda _: {"conninfo": raw})
    assert database_roles.main(["check"]) == 2


@pytest.mark.parametrize("step", ["_give", "_differences"])
def test_a_failure_in_the_middle_leaves_the_grants(
    roles: RoleSet, raw: str, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    with psycopg.connect(raw, autocommit=True) as conn:
        execute(conn, "GRANT DELETE ON sources TO {}", roles.role(Role.API))
        before = acl(conn)

        def fail(*_: object) -> None:
            raise psycopg.errors.QueryCanceled("synthetic")

        monkeypatch.setattr(database_roles, step, fail)
        with pytest.raises(psycopg.errors.QueryCanceled):
            database_roles.execute("apply", roles.prefix, conninfo=raw)
        assert acl(conn) == before


def test_apply_waits_for_a_migration(roles: RoleSet, raw: str) -> None:
    with psycopg.connect(raw, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        before = acl(holder)
        found: list[list[str]] = []
        waiting = threading.Thread(
            target=lambda: found.append(database_roles.execute("apply", roles.prefix, conninfo=raw))
        )
        waiting.start()
        waits = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        while not holder.execute(waits).fetchall():
            assert waiting.is_alive()
        assert acl(holder) == before
        holder.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        waiting.join(60)
    assert found == [[]]


@pytest.mark.anyio
async def test_apply_while_a_process_is_at_work(roles: RoleSet, ready: str, tmp_path: Path) -> None:
    """The process sees the rights of before or of after, which are the same."""
    with denials() as refused:
        async with metrics_work(Place(roles, ready, tmp_path)) as work:
            applying = asyncio.create_task(
                asyncio.to_thread(database_roles.execute, "apply", roles.prefix, conninfo=ready)
            )
            await work()
            while not applying.done():
                await work()
            assert await applying == []
            await work()
    assert refused == []
