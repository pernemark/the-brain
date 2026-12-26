"""Harness of the console write API (M13-6): the operator app with a connector type of the test's
own, real PostgreSQL, a real directory for entered credentials, and the contract check of M13-9 on
every answer the contract describes. Synthetic data only."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from brain.config import Settings
from brain.core import connector_api, engine_source
from brain.core.catalog import secret_bindings, sources
from brain.core.connector_api import SecretUnavailable
from brain.core.engine_source import Loaded
from brain.core.source_secret_names_policy import source_secret_name
from brain.testing.fake_connector import FakeBackend
from tests.console.contract_check import ANSWERS, problems_of
from tests.operations.console_support import LIST, UNKNOWN, Console, build_console, directories
from tests.operations.onboard_support import DeskConnector
from tests.operations.support import NOW, REQUEST_ID, AConn, operator, settings

_numbers = itertools.count(1)
_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CHECKED = frozenset({200, 201, 202, 404, 409, 413, 422})
VALUE = "synthetic-credential-value"
ENTERED = {"token_ref": "console:token"}


async def until(condition: Callable[[], Any]) -> None:
    async with asyncio.timeout(15):
        while not condition():
            await asyncio.sleep(0.01)


def request_name(method: str, path: str) -> str:
    """The contract's own line of a request, or that of any request, whose refusals are alike."""
    shown = _ID.sub("{id}", path.lstrip("/"))
    shown = re.sub(r"/credentials/[a-z][a-z0-9_]{0,63}$", "/credentials/{field}", shown)
    name = f"{method} {shown}"
    return name if name in ANSWERS else "GET api/sources/{id}"


def seen(source: dict[str, Any]) -> dict[str, Any]:
    """The body of ``test``: the settings are those of ``source`` as it was read."""
    return {"expected_digest": source["settings_digest"]}


def stated(source: dict[str, Any]) -> dict[str, Any]:
    """The body of ``enable``, and the first keys of an edit, a store and an approval: the source is
    in the state in which it was read (M13-40)."""
    return {**seen(source), "shown_state": source["source_state"]}


def shown(source: dict[str, Any]) -> dict[str, Any]:
    """:func:`stated`, by a page that showed that nobody has confirmed these settings (M13-31)."""
    return {**stated(source), "unconfirmed_shown": True}


def shown_for_a_test(source: dict[str, Any]) -> dict[str, Any]:
    """:func:`shown`, for ``test``, which does not have the state."""
    return {**seen(source), "unconfirmed_shown": True}


def posted(source: dict[str, Any], action: str) -> dict[str, Any]:
    return {"enable": stated, "test": seen}.get(action, lambda _: {})(source)


@dataclass
class Bench:
    """One test's app, database connection, connector and directories."""

    console: Console
    conn: AConn
    url: str
    changes: dict[str, Any]
    type: str
    backend: FakeBackend
    connector: DeskConnector

    @property
    def settings(self) -> Settings:
        return settings(**self.changes)

    @property
    def entered(self) -> Path:
        found: Path = self.changes["source_secrets_dir"]
        return found

    def rebuilt(self, **changes: Any) -> Bench:
        """The same with other settings, or other ``connections``, in an app of its own."""
        kept = {key: changes.pop(key) for key in ("connections", "clock") if key in changes}
        used = {**self.changes, **changes}
        used = {key: value for key, value in used.items() if value is not None}
        console = build_console(
            self.url, connector_types=[self.type], fake=self.console.fake, **kept, **used
        )
        return Bench(console, self.conn, self.url, used, self.type, self.backend, self.connector)

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        content: Any = None,
        token: str | None = None,
    ) -> httpx.Response:
        """The raw answer to a request below ``/api/sources``; an operator's unless a token is
        given. What the contract describes is checked against it."""
        headers = {
            "X-Request-ID": REQUEST_ID,
            "Authorization": f"Bearer {token or self.console.token()}",
        }
        data = content if body is None else json.dumps(body).encode()
        transport = httpx.ASGITransport(app=self.console.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.request(method, LIST + path, headers=headers, content=data)
        if response.status_code in CHECKED:
            name = request_name(method, LIST + path)
            assert problems_of(name, response.status_code, response.content) == [], response.text
        return response

    async def ok(self, method: str, path: str, body: object = None) -> dict[str, Any]:
        response = await self.send(method, path, body)
        assert response.status_code in (200, 201, 202), response.text
        found: dict[str, Any] = response.json()
        return found

    async def refused(
        self, method: str, path: str, body: object = None, *, content: Any = None
    ) -> tuple[int, str, str | None]:
        """The status, code and field of a refusal that changed no row of any table."""
        before = await self.everything()
        response = await self.send(method, path, body, content=content)
        assert await self.everything() == before, response.text
        assert response.status_code in (404, 409, 413, 422), response.text
        error = response.json()["error"]
        return response.status_code, error["code"], error["field"]

    # --- requests -------------------------------------------------------------------------------

    def definition(self, name: str = "wiki", config: object = None, **keys: Any) -> dict[str, Any]:
        found = {
            "name": name,
            "connector_type": self.type,
            "schedule": None,
            "reconcile_schedule": None,
            "settings": {} if config is None else config,
        }
        return {**found, **keys}

    async def add(self, name: str = "wiki", config: object = None, **keys: Any) -> dict[str, Any]:
        source: dict[str, Any] = (await self.ok("POST", "", self.definition(name, config, **keys)))[
            "source"
        ]
        return source

    async def detail(self, source: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = (await self.ok("GET", f"/{source['id']}"))["source"]
        return found

    def edit(self, source: dict[str, Any], config: object, **keys: Any) -> dict[str, Any]:
        """The body of an edit of the source as it was read."""
        found = {
            **stated(source),
            "schedule": source["schedule"],
            "reconcile_schedule": source["reconcile_schedule"],
            "settings": config,
        }
        return {**found, **keys}

    def edit_by_a_client(self, source: dict[str, Any], config: object, **keys: Any) -> Any:
        """The same for the tool, which does not have the state (M13-40)."""
        found = self.edit(source, config, **keys)
        found.pop("shown_state", None)
        return found

    async def edited(self, source: dict[str, Any], config: object, **keys: Any) -> dict[str, Any]:
        found: dict[str, Any] = (
            await self.ok("PUT", f"/{source['id']}", self.edit(source, config, **keys))
        )["source"]
        return found

    async def store(
        self, source: dict[str, Any], value: str = VALUE, field: str = "token"
    ) -> dict[str, Any]:
        body = {**stated(source), "value": value}
        found: dict[str, Any] = (
            await self.ok("PUT", f"/{source['id']}/credentials/{field}", body)
        )["source"]
        return found

    async def approve(self, source: dict[str, Any], *names: str) -> dict[str, Any]:
        """Approve ``names``, or everything the settings reference."""
        listed = list(names) or [each["name"] for each in source["references"]]
        body = {**stated(source), "references": listed}
        found: dict[str, Any] = (await self.ok("POST", f"/{source['id']}/approve", body))["source"]
        return found

    async def post(self, source: dict[str, Any], action: str) -> dict[str, Any]:
        """``action`` on the source as it was read."""
        return await self.ok("POST", f"/{source['id']}/{action}", posted(source, action))

    async def ready(self, name: str = "wiki", config: Any = None, *, on: bool = False) -> Any:
        """A source with a stored and approved credential."""
        source = await self.approve(await self.store(await self.add(name, config or ENTERED)))
        return (await self.post(source, "enable"))["source"] if on else source

    # --- the state ------------------------------------------------------------------------------

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        cursor = await self.conn.execute(query.encode(), params)
        return [] if cursor.description is None else [tuple(r) for r in await cursor.fetchall()]

    async def everything(self) -> dict[str, list[str]]:
        tables = await self.rows(
            "SELECT relname FROM pg_class WHERE relkind = 'r' "
            "AND relnamespace = 'public'::regnamespace"
        )
        found = {}
        for (table,) in tables:
            held = await self.rows(f'SELECT t::text FROM "{table}" t')
            found[table] = sorted(row[0] for row in held)
        assert "sources" in found
        return found

    def file(self, source: dict[str, Any], field: str = "token") -> Path:
        return self.entered / source_secret_name(UUID(source["id"]), field)

    def files(self) -> list[str]:
        return sorted(os.listdir(self.entered))

    async def job_reads(self, source: dict[str, Any], key: str = "token_ref") -> str | None:
        """What the next job of the source reads under ``key``, by the engine's own source; None
        when the engine refuses."""
        source_id = UUID(source["id"])
        row = await sources.get(self.conn, source_id)
        assert row is not None
        loaded = Loaded(row, await secret_bindings.get(self.conn, source_id))
        try:
            return (await engine_source.source_for(loaded, self.settings)).secret(key).reveal()
        except SecretUnavailable:
            return None

    async def connection(self) -> AConn:
        """Another connection; the caller closes it."""
        return await psycopg.AsyncConnection.connect(self.url, autocommit=True)


async def make_bench(url: str, conn: AConn, base: Path, **changes: Any) -> Bench:
    name = f"bench{next(_numbers)}"
    backend = FakeBackend()
    connector = DeskConnector(backend, name)
    connector_api.register(name, lambda: connector)
    await operator(conn)
    used = {**directories(base), **changes}
    console = build_console(url, connector_types=[name], **used)
    return Bench(console, conn, url, used, name, backend, connector)


class BlockedCall:
    """``os.<name>`` blocks until :meth:`release` when it is called in a thread of the console's
    directory: a volume that hangs in the middle of an operation."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        self.entered = threading.Event()
        self.threads: list[threading.Thread] = []
        self._go = threading.Event()
        self._real = getattr(os, name)
        monkeypatch.setattr(os, name, self._call)

    def _call(self, *args: Any, **kwargs: Any) -> Any:
        if threading.current_thread().name == "operator-credential-directory":
            self.threads.append(threading.current_thread())
            self.entered.set()
            assert self._go.wait(60)
        return self._real(*args, **kwargs)

    def fail(self) -> None:
        """The call that is held, or else the next one, ends with an error instead."""
        real = self._real

        def broken(*_: Any, **__: Any) -> Any:
            self._real = real
            raise OSError("synthetic")

        self._real = broken

    def release(self) -> None:
        self._go.set()


__all__ = [
    "NOW",
    "UNKNOWN",
    "Bench",
    "BlockedCall",
    "datetime",
    "make_bench",
    "posted",
    "seen",
    "shown",
    "shown_for_a_test",
    "stated",
    "until",
]
