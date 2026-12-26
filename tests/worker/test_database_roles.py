"""The worker and the console as processes of their own, each with a login user of its database role
(M12-36 criterion 3). What the roles do in full is in ``tests/operations/test_role_runs.py``. Real
processes and database, synthetic data only."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from brain.operations.database_grants_policy import Role
from tests.operations.database_role_support import RoleSet, granted_database, role_set
from tests.worker import console_process
from tests.worker.console_process import API, ENTERED, Site
from tests.worker.support import enqueue, state_of, until
from tests.worker.test_main import launcher_args, started

DENIED = "InsufficientPrivilege"


@pytest.fixture
def roles() -> Iterator[RoleSet]:
    with role_set() as made:
        yield made


@pytest.fixture
def database(roles: RoleSet) -> Iterator[str]:
    with granted_database(roles) as url:
        yield url


@pytest.mark.anyio
async def test_the_worker_process(roles: RoleSet, database: str, tmp_path: Path) -> None:
    kind = f"wk_{uuid4().hex[:8]}"
    job = await enqueue(database, kind, f"{kind}:one")
    (tmp_path / "release").write_text("go\n")
    own = roles.url(database, Role.WORKER)
    with started(own, tmp_path, *launcher_args(kind, tmp_path)) as worker:
        await asyncio.to_thread(worker.wait_for_text, "worker_started")

        async def done() -> bool:
            return await state_of(database, job) == "succeeded"

        await until(done)
        worker.process.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(worker.wait) == 0
    assert DENIED not in worker.output()


def test_the_console_process(roles: RoleSet, database: str, tmp_path: Path) -> None:
    site = Site(database, tmp_path, roles.url(database, Role.CONSOLE))
    site.identity()
    with console_process.started(site) as process:
        source = process.add(ENTERED)
        method, path, body = process.storing(source)
        assert process.send(method, path, body).status_code == 200
        source = process.source("GET", f"/{source['id']}")
        assert site.file(source["id"]).exists()
        approval = {
            **console_process.stated(source),
            "references": [each["name"] for each in source["references"]],
        }
        source = process.source("POST", f"/{source['id']}/approve", approval)
        for action, code in (("test", 200), ("enable", 200), ("sync", 202), ("disable", 200)):
            sent = {
                "test": {"expected_digest": source["settings_digest"]},
                "enable": console_process.stated(source),
            }.get(action, {})
            answer = process.send("POST", f"{API}/{source['id']}/{action}", sent)
            assert answer.status_code == code, (answer.text, process.shown())
        assert process.send("GET", "/metrics").status_code == 200
        for path in (
            *("/api/gaps", "/api/stalls", "/api/operator?name=operator"),
            f"/api/collections?source={source['id']}",
            f"/api/database-roles?prefix={roles.prefix}",
        ):
            answer = process.send("GET", path)
            assert answer.status_code == 200, (path, answer.text, process.shown())
        assert answer.json()["differences"] == []
        assert process.send("DELETE", f"{API}/{source['id']}").status_code == 200
        process.stop(signal.SIGTERM)
        assert process.ended()[0] == 0
        assert DENIED not in process.shown()
        assert roles.password not in process.shown()
    assert site.sql("SELECT kind, state FROM jobs") == [("sync", "queued")]
