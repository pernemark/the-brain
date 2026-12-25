"""Requests of an operator that the request runner carries out (M13-22): rows that the owner of the
table puts there, the runner's loop in the test's process and the runner as a process of its own,
both with the login of the role ``brain_purge``. Real services, synthetic data only."""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psycopg

from brain.config import Settings
from brain.core import operator_request_process, operator_requests, service_identities
from brain.core.operator_request_policy import ACTIONS, RUNNER
from brain.core.operator_request_process import Own
from brain.core.operator_requests import Request
from brain.operations import runner_steps
from brain.operations.database_grants_policy import Role
from brain.testing import services
from tests.core.content_store_support import write_secrets
from tests.core.operator_request_support import ASKER, PERSON, put
from tests.operations.database_role_support import RoleSet, command_environment
from tests.operations.purge_support import PurgeWorld
from tests.worker.support import database_fields
from tests.worker.test_main import Worker

REPO = Path(__file__).resolve().parents[2]
BOUND = 120.0
CANARY = "LEAK-CANARY-TEXT"
COUNT = {"action": "count_purge"}
PURGE = {"action": "purge"}
CHECK = {"action": "check_content_store"}
BUCKET = {"action": "ensure_bucket"}


def repair(*, missing: bool = False, unknown: bool = False) -> dict[str, Any]:
    return {
        "action": "repair_content_store",
        "allow_missing": missing,
        "allow_unknown": unknown,
    }


def report(request: Request) -> tuple[str, str | None, Any]:
    """The outcome, the code and the report of the one step."""
    assert request.result is not None
    (step,) = request.result["steps"]
    return step["outcome"], step["code"], step["report"]


async def until(done: Callable[[], Awaitable[bool]]) -> None:
    """Until that state is there; the bound only ends a test that failed."""
    async with asyncio.timeout(BOUND):
        while not await done():
            await asyncio.sleep(0.02)


@dataclass
class Site:
    """A database with requests, and the runner's settings as fields and as variables."""

    url: str
    own: str = field(repr=False)  # the same database with the login of the runner's role
    directory: Path
    fields: dict[str, Any] = field(repr=False)

    def settings(self, **changed: Any) -> Settings:
        return Settings.model_validate({**self.fields, **changed})

    @contextlib.asynccontextmanager
    async def connect(self) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            yield conn

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        async with self.connect() as conn:
            cursor = await conn.execute(query.encode(), params or None)
            return [] if cursor.description is None else await cursor.fetchall()

    # --- the requests ----------------------------------------------------------------------------

    async def identities(self) -> None:
        async with self.connect() as conn:
            for name in (ASKER, PERSON):
                await service_identities.upsert(conn, name)

    async def disable(self, name: str) -> None:
        async with self.connect() as conn:
            await service_identities.set_enabled(conn, name, False)

    async def ask(self, step: dict[str, Any], **more: Any) -> int:
        """A queued request of the runner, confirmed by a person when its action needs one."""
        columns = {
            "performer": RUNNER,
            "steps": [step],
            "needs_person": ACTIONS[step["action"]].person,
            **more,
        }
        async with self.connect() as conn:
            return await put(conn, "queued", **columns)

    async def get(self, number: int) -> Request:
        async with self.connect() as conn:
            found = await operator_requests.get(conn, number)
        assert found is not None
        return found

    async def ended(self, number: int) -> Request:
        async def there() -> bool:
            return (await self.get(number)).state in ("done", "failed")

        await until(there)
        return await self.get(number)

    async def counted(self, **changed: Any) -> dict[str, int]:
        """A count that is done, as the person saw it: what is due."""
        (count,) = await self.carried(await self.ask(COUNT), **changed)
        assert count.state == "done", count.result
        return dict(report(count)[2]["due"])

    # --- the runner ------------------------------------------------------------------------------

    @contextlib.asynccontextmanager
    async def loop(
        self, *, sleep: runner_steps.Sleep = asyncio.sleep, **changed: Any
    ) -> AsyncIterator[asyncio.Event]:
        """The runner's part without its process. The event stops it."""
        stop, crashes = asyncio.Event(), list[BaseException]()
        own = Own(self.settings(**changed))
        task = asyncio.create_task(
            operator_request_process.run(
                own,
                RUNNER,
                stop,
                carry_out=runner_steps.carrying_out(own, sleep=sleep),
                stop_seconds=BOUND,
                crashed=crashes.append,
            )
        )
        try:
            yield stop
        finally:
            stop.set()
            assert await asyncio.wait_for(task, 2 * BOUND), "work was left behind at the stop"
            assert crashes == []

    async def gone(self) -> None:
        """Until the server has ended every session of the runner, and with them their locks."""
        user = self.fields["database_user"]

        async def none() -> bool:
            asked = "SELECT count(*) FROM pg_stat_activity WHERE usename = %s"
            return await self.rows(asked, user) == [(0,)]

        await until(none)

    async def over(self, number: int) -> None:
        """The lease of a request that nobody extends any more is over now."""
        await self.rows(
            "UPDATE operator_requests SET lease_until = now() - interval '1 second' "
            "WHERE number = %s",
            number,
        )

    async def carried(self, *numbers: int, **changed: Any) -> list[Request]:
        """These, carried out by a loop that starts now."""
        async with self.loop(**changed):
            return [await self.ended(number) for number in numbers]

    def environment(self, **changed: str | None) -> dict[str, str]:
        """The variables of the process; None takes one away."""
        names = {f"BRAIN_{name.upper()}": str(value) for name, value in self.fields.items()}
        path = os.pathsep.join([str(REPO / "src"), str(REPO)])  # the launchers of the tests
        made: dict[str, str | None] = {**command_environment(self.own, self.directory), **names}
        made.update({"PYTHONPATH": path, **changed})
        return {name: value for name, value in made.items() if value is not None}

    @contextlib.contextmanager
    def process(self, *arguments: str, **changed: str | None) -> Iterator[Worker]:
        """The runner as it is deployed, or a launcher of the tests."""
        out, err = self.directory / "stdout.txt", self.directory / "stderr.txt"
        with out.open("wb") as stdout, err.open("wb") as stderr:
            process = subprocess.Popen(
                [sys.executable, "-m", *(arguments or ("brain.operations.request_runner",))],
                cwd="/",
                env=self.environment(**changed),
                stdout=stdout,
                stderr=stderr,
            )
        values = [path.read_text().strip() for path in self.directory.glob("*_*") if path.is_file()]
        try:
            yield Worker(process, out, err, tuple(value for value in values if value))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=BOUND)


def site_on(url: str, roles: RoleSet, directory: Path, fields: dict[str, Any]) -> Site:
    """The settings ``fields`` for the login of ``brain_purge``, whose secrets are its own files."""
    own = roles.url(url, Role.PURGE)
    write_secrets(
        directory,
        services.require(services.S3_ACCESS_KEY),
        services.require(services.S3_SECRET_KEY),
    )
    return Site(url, own, directory, {**fields, **database_fields(own, directory)})


async def purge_site(world: PurgeWorld, roles: RoleSet, directory: Path) -> Site:
    """The runner beside the world of a purge, with both identities."""
    made = site_on(world.url, roles, directory, world.fields)
    await made.identities()
    return made
