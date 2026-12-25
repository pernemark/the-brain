"""Harness of the console read API (M13-5): the operator app with connector types, a real
directory for entered credentials, and the contract check of M13-9 on every 200 and 404."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from brain.core.catalog.secret_bindings import bind
from brain.core.identity import CallerAuthenticator
from brain.core.secret_binding_policy import config_digest
from brain.core.source_secret_names_policy import source_secret_name
from brain.operations.app import create_operator_app
from brain.testing.fake_identity import FakeAuthenticator
from tests.console.contract_check import problems_of
from tests.operations.support import (
    HOUR,
    OPERATOR,
    REQUEST_ID,
    AConn,
    Clock,
    CountingConnections,
    fetch,
    settings,
)

LIST = "/api/sources"
TYPES = ("web", "files")
UNKNOWN = "00000000-0000-4000-8000-000000000000"
NOT_FOUND_BODY = b'{"error":{"code":"not_found","field":null,"message":"There is no such source."}}'


class ActiveConnections(CountingConnections):
    """Also knows how many borrowed connections are out right now."""

    active = 0

    @asynccontextmanager
    async def _connect(self) -> AsyncIterator[Any]:
        async with super()._connect() as conn:
            self.active += 1
            try:
                yield conn
            finally:
                self.active -= 1


def directories(base: Path) -> dict[str, Any]:
    """The two secret directories, as settings."""
    (base / "secrets").mkdir(mode=0o700)
    (base / "entered").mkdir(mode=0o750)
    return {"secrets_dir": base / "secrets", "source_secrets_dir": base / "entered"}


@dataclass
class Console:
    app: FastAPI
    fake: FakeAuthenticator
    connections: Any
    clock: Clock

    def token(self, kind: str = "service", name: str = OPERATOR) -> str:
        return self.fake.issue(kind, name, HOUR)  # type: ignore[arg-type]

    async def get(self, path: str, token: str | None = None) -> httpx.Response:
        """The raw answer; an operator's token unless one is given."""
        sent = [("X-Request-ID", REQUEST_ID)]
        sent.append(("Authorization", f"Bearer {token or self.token()}"))
        response = await fetch(self.app, path, sent)
        if response.status_code in (200, 404) and path.startswith(LIST):
            route = "GET api/sources" if path == LIST else "GET api/sources/{id}"
            assert problems_of(route, response.status_code, response.content) == []
        return response

    async def list(self) -> dict[str, Any]:
        response = await self.get(LIST)
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found

    async def named(self) -> dict[str, dict[str, Any]]:
        return {each["name"]: each for each in (await self.list())["sources"]}

    async def detail(self, source_id: UUID) -> dict[str, Any]:
        response = await self.get(f"{LIST}/{source_id}")
        assert response.status_code == 200, response.text
        found: dict[str, Any] = response.json()
        return found


def build_console(
    url: str,
    *,
    authenticator: CallerAuthenticator | None = None,
    mcp_authenticator: CallerAuthenticator | None = None,
    connector_types: Collection[str] | None = TYPES,
    connections: Any = None,
    fake: FakeAuthenticator | None = None,
    clock: Clock | None = None,
    **changes: Any,
) -> Console:
    fake = fake or FakeAuthenticator()
    connections = connections or ActiveConnections(url)
    clock = clock or Clock()
    app = create_operator_app(
        settings(**changes),
        authenticator=authenticator or fake,
        connections=connections,
        clock=clock,
        connector_types=connector_types,
        mcp_authenticator=mcp_authenticator,
    )
    return Console(app, fake, connections, clock)


async def add(
    conn: AConn,
    name: str,
    *,
    connector_type: str = "web",
    enabled: bool = True,
    config: dict[str, Any] | None = None,
    schedule: str | None = None,
    reconcile_schedule: str | None = None,
    removed_at: datetime | None = None,
) -> UUID:
    """A source row written with SQL, so it may hold what the catalog's writer refuses."""
    cursor = await conn.execute(
        "INSERT INTO sources (connector_type, name, config, schedule, reconcile_schedule, enabled,"
        " removed_at) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            connector_type,
            name,
            json.dumps(config or {}),
            schedule,
            reconcile_schedule,
            enabled and removed_at is None,
            removed_at,
        ),
    )
    row = await cursor.fetchone()
    assert row is not None
    return UUID(str(row[0]))


async def configure(conn: AConn, source_id: UUID, config: dict[str, Any]) -> None:
    await conn.execute(
        "UPDATE sources SET config = %s WHERE id = %s", (json.dumps(config), source_id)
    )


async def approve(conn: AConn, source_id: UUID, *names: str) -> None:
    """Bind ``names`` to the source's current configuration."""
    row = await (
        await conn.execute("SELECT connector_type, config FROM sources WHERE id = %s", (source_id,))
    ).fetchone()
    assert row is not None
    await bind(
        conn,
        source_id,
        list(names),
        expected_config_digest=config_digest(row[0], row[1]),
        settings_named=None,
    )


def own(source_id: UUID, field: str = "token") -> str:
    return source_secret_name(source_id, field)


class BlockedListing:
    """``os.listdir`` of an open directory blocks until :meth:`release`; a stand-in for a dead
    mount. ``threads`` holds the threads that entered it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.entered = threading.Event()
        self.threads: list[threading.Thread] = []
        self._go = threading.Event()
        self._real = os.listdir
        monkeypatch.setattr(os, "listdir", self._listdir)

    def _listdir(self, path: Any = ".") -> list[Any]:
        if isinstance(path, int):
            self.threads.append(threading.current_thread())
            self.entered.set()
            assert self._go.wait(30)
        return self._real(path)

    def release(self) -> None:
        self._go.set()


class Before:
    """A connection that runs ``action`` once, before the first statement that holds ``text``."""

    def __init__(self, inner: AConn, text: str, action: Callable[[], Any]) -> None:
        self._inner = inner
        self._text = text
        self._action: Callable[[], Any] | None = action

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def execute(self, query: Any, params: Any = None) -> Any:
        if self._action is not None and self._text in str(query):
            action, self._action = self._action, None
            await action()
        return await self._inner.execute(query, params)
