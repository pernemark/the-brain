"""Who may remove an earlier revision (M12-111 criterion 8): the command as ``brain_operator``
counts and cannot remove, as ``brain_purge`` it does both. Real services, synthetic data."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from brain.operations import database_roles
from brain.operations.database_grants_policy import Role, rights
from tests.core.retired_support import HOLD_SRC
from tests.operations.database_role_support import (
    command_environment,
    granted_database,
    role_set,
)
from tests.operations.purge_support import purge_world
from tests.operations.revisions_support import BETA, ITEM, history

pytestmark = pytest.mark.anyio

REPO = Path(__file__).resolve().parents[2]


def test_who_may_write_the_revisions() -> None:
    writes = {
        role: sorted(
            right.column or "*"
            for right in rights(role)
            if right.name == "asset_revisions" and right.privilege == "UPDATE"
        )
        for role in (Role.OPERATOR, Role.PURGE, Role.CONSOLE, Role.API, Role.METRICS)
    }
    assert writes.pop(Role.PURGE) == [
        "canonical_url",
        "content_hash",
        "crawl_status",
        "media_type",
        "owner",
        "reason",
    ]
    assert set(map(tuple, writes.values())) == {()}


def test_the_columns_of_the_jobs_that_the_purge_reads() -> None:
    """M12-130: to see that a job runs, and for which source; nothing else and no write."""
    with (
        role_set() as roles,
        granted_database(roles) as url,
        psycopg.connect(roles.url(url, Role.PURGE), autocommit=True) as conn,
    ):
        may = (
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'jobs' "
            "AND has_column_privilege('jobs', column_name, %s)"
        )
        assert {row[0] for row in conn.execute(may, ("SELECT",))} == {
            "kind",
            "payload",
            "state",
        }
        for privilege in ("INSERT", "UPDATE"):
            assert conn.execute(may, (privilege,)).fetchall() == []
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT lease_owner FROM jobs")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM jobs")


async def test_the_command_as_each_role(tmp_path: Path) -> None:
    with role_set() as roles, granted_database(roles) as url:
        async with purge_world(url, tmp_path) as world:
            await history(world)

            def command(role: Role, *argv: str) -> tuple[int, str, str]:
                secrets = tmp_path / role.value
                settings = world.environment()
                del settings["BRAIN_SECRETS_DIR"]
                database = {k: v for k, v in settings.items() if k.startswith("BRAIN_DATABASE")}
                for name in database:
                    del settings[name]
                env = command_environment(roles.url(url, role), secrets, **settings)
                for file in Path(world.fields["secrets_dir"]).iterdir():
                    if file.name != "database_password":
                        (secrets / file.name).write_text(file.read_text())
                done = subprocess.run(
                    [sys.executable, "-m", "brain.operations.revisions", *argv],
                    cwd=REPO,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                assert "Traceback" not in done.stderr
                return done.returncode, done.stdout, done.stderr

            of = ("--source", HOLD_SRC, "--item", ITEM, "--json")
            code, out, err = await asyncio.to_thread(command, Role.OPERATOR, "count", *of)
            assert code == 0, err
            listed = json.loads(out)
            assert {each["size"] for each in listed["revisions"]} == {None}
            removal = ("remove", *of, "--all-earlier", "--expected", listed["digest"])
            before = await world.everything()
            code, out, err = await asyncio.to_thread(command, Role.OPERATOR, *removal)
            assert (code, out) == (1, ""), err
            assert "InsufficientPrivilege" in err
            assert await world.everything() == before

            code, out, err = await asyncio.to_thread(command, Role.PURGE, *removal)
            assert code == 0, err
            assert len(json.loads(out)["removed"]) == 3
            assert not any(BETA.encode() == data for data in world.objects().values())
        assert database_roles.execute("check", roles.prefix, conninfo=url) == []
