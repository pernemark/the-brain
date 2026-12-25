"""Both ends of a connection notice that the other is gone (M12-57, ``docs/work/M12-57.md``). Real
PostgreSQL, synthetic data only.

What the operating systems make of the values, a cut path and its times, is measured by hand
between containers (the pull request has the commands). Here: every connection has the values, and
one that the client's own time-out has ended while it was idle is not handed out.
"""

from __future__ import annotations

import os
import select
import socket
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from brain.config import Settings
from brain.core import content_check, db, migrate
from brain.core.db import ping
from brain.testing.freezing_proxy import FreezingProxy
from tests.core.test_db_ended import (
    all_at_once,
    behind,
    block,
    database,
    observe,
    shows,
    until,
    whole,
)

pytestmark = pytest.mark.anyio

CLIENT = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
    "tcp_user_timeout": 60_000,
}
SERVER = {
    "tcp_keepalives_idle": "30",
    "tcp_keepalives_interval": "10",
    "tcp_keepalives_count": "15",
    "tcp_user_timeout": "180000",
}
SETTINGS = "SELECT name, setting FROM pg_settings WHERE name = ANY(%s)"
_OPTIONS = {
    "keepalives": (socket.SOL_SOCKET, socket.SO_KEEPALIVE),
    "keepalives_idle": (socket.IPPROTO_TCP, socket.TCP_KEEPIDLE),
    "keepalives_interval": (socket.IPPROTO_TCP, socket.TCP_KEEPINTVL),
    "keepalives_count": (socket.IPPROTO_TCP, socket.TCP_KEEPCNT),
    "tcp_user_timeout": (socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT),
}


def client_values(fileno: int) -> dict[str, int]:
    """What the socket of a connection has."""
    with socket.socket(fileno=os.dup(fileno)) as own:
        return {name: own.getsockopt(*option) for name, option in _OPTIONS.items()}


def settings_of(url: str, secrets: Path) -> Settings:
    parts = conninfo_to_dict(url)
    (secrets / "database_password").write_text(str(parts["password"]))
    return Settings(
        secrets_dir=secrets,
        database_host=str(parts["host"]),
        database_port=int(str(parts["port"])),
        database_name=str(parts["dbname"]),
        database_user=str(parts["user"]),
    )


async def server_values(conn: psycopg.AsyncConnection[Any], *names: str) -> dict[str, str]:
    cursor = await conn.execute(SETTINGS, ([*SERVER, *names],))
    return dict(await cursor.fetchall())


# --- criterion 3: every connection has the values ----------------------------------------------


async def test_a_pooled_connection_has_the_values_of_both_ends(
    migrated_database_url: str, tmp_path: Path
) -> None:
    async with (
        database(migrated_database_url, tmp_path, 1) as used,
        used.connection() as conn,
    ):
        assert client_values(conn.fileno()) == CLIENT
        assert await server_values(conn) == SERVER


Seen = list[tuple[dict[str, int], dict[str, str]]]


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Seen:
    """The values of both ends of every connection that is opened with ``psycopg``, as it opens."""
    seen: Seen = []
    make, make_async = psycopg.connect, psycopg.AsyncConnection.connect

    def connect(*args: Any, **kwargs: Any) -> Any:
        conn = make(*args, **kwargs)
        with conn.cursor() as cursor:
            found = dict(cursor.execute(SETTINGS, (list(SERVER),)).fetchall())
        seen.append((client_values(conn.fileno()), found))
        return conn

    async def connect_async(*args: Any, **kwargs: Any) -> Any:
        conn = await make_async(*args, **kwargs)
        seen.append((client_values(conn.fileno()), await server_values(conn)))
        return conn

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(psycopg.AsyncConnection, "connect", connect_async)
    return seen


async def test_the_readiness_check_and_the_commands_have_them(
    migrated_database_url: str, tmp_path: Path, opened: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_of(migrated_database_url, tmp_path)
    assert await ping(settings)

    async def nothing(*_: object, **__: object) -> None: ...

    monkeypatch.setattr(content_check, "check", nothing)  # what the command does is not asked here
    monkeypatch.setattr(content_check, "S3ContentStore", lambda *_: None)
    await content_check.execute(settings, dry_run=True, allow_missing=False, allow_unknown=False)
    migrations = Path(__file__).parents[2] / "migrations"
    assert migrate.upgrade(migrations, **db.connection_kwargs(settings)) == []
    assert opened == [(CLIENT, SERVER)] * 3


@pytest.mark.parametrize("own", ["none", *SERVER])
async def test_what_a_deployment_asks_for_stays_in_force(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    """Another setting of ``PGOPTIONS`` is kept, and one of the four has the deployment's value."""
    asked = {"statement_timeout": "123456"} | ({} if own == "none" else {own: "77"})
    monkeypatch.setenv("PGOPTIONS", " ".join(f"-c {name}={asked[name]}" for name in asked))
    async with (
        database(migrated_database_url, tmp_path, 1) as used,
        used.connection() as conn,
    ):
        assert await server_values(conn, "statement_timeout") == SERVER | asked


# --- criterion 4: a pool whose idle connections were ended by the client's own time-out ---------


def fill(conn: psycopg.AsyncConnection[Any]) -> None:
    """Send until the kernel takes no more: from then on the other end takes nothing."""
    try:
        while True:
            os.write(conn.fileno(), bytes(65_536))
    except (BlockingIOError, TimeoutError):  # or its time was up between the look and this
        pass


def given_up(conn: psycopg.AsyncConnection[Any]) -> Callable[[], bool]:
    def look() -> bool:
        if shows(conn, select.POLLHUP):
            return True
        fill(conn)
        return False

    return look


async def test_a_pool_whose_connections_the_client_gave_up_serves(
    migrated_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other end takes no data, and the kernel ends the connection after the client's time,
    shortened here. The server has said nothing and still has the session."""
    monkeypatch.setitem(db.CLIENT_NOTICES, "tcp_user_timeout", 1000)
    async with behind(FreezingProxy, migrated_database_url, tmp_path) as (proxy, used):
        (old,) = await all_at_once(used, 1)
        pid = old.info.backend_pid
        proxy.freeze()
        await until(given_up(old))
        query = "SELECT count(*) FROM pg_stat_activity WHERE pid = %s"
        assert observe(migrated_database_url, query, pid) == 1
        assert not old.closed  # psycopg does not know it
        assert isinstance(used._pool.kwargs, dict)  # new ones past the frozen path
        used._pool.kwargs["port"] = conninfo_to_dict(migrated_database_url)["port"]
        assert await block(used) != pid
        assert old.closed
        await whole(used, 1)
