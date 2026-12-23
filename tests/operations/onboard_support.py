"""Harness of source onboarding (M12-8): the command in-process on a real database, with a
connector type of the test's own. Synthetic names, configurations and values only.

The command runs in a thread, as ``retire_support`` does: it has its own event loop. The connector
is registered by the test, so the command is given no connectors to register.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from brain.config import Settings
from brain.core import connector_api
from brain.core.catalog import sources
from brain.core.connector_api import ChangeBatch, Checkpoint, Discovery, Source
from brain.core.secret_binding_policy import config_digest
from brain.testing.fake_connector import FakeBackend, FakeConnector
from brain.worker import onboard as entry
from tests.worker.support import database_fields

EMBED = "embed_token"
Hook = Callable[[Source], Awaitable[None]]
_numbers = itertools.count(1)


class DeskConnector(FakeConnector):
    """The fake connector, which reads ``credential_ref`` first when the configuration has one.
    ``hook`` runs in ``discover``; ``page_hook`` in ``changes``."""

    def __init__(self, backend: FakeBackend, connector_type: str) -> None:
        super().__init__(
            backend,
            connector_type=connector_type,
            principal_namespaces=frozenset({connector_type}),
        )
        self.read: list[str] = []
        self.sources: list[Source] = []
        self.checkpoints: list[Checkpoint | None] = []
        self.hook: Hook | None = None
        self.page_hook: Hook | None = None

    async def discover(self, source: Source) -> Discovery:
        self.sources.append(source)
        if "credential_ref" in source.config:
            self.read.append(source.secret("credential_ref").reveal())
        if self.hook is not None:
            await self.hook(source)
        return await super().discover(source)

    async def changes(self, source: Source, checkpoint: Checkpoint | None) -> ChangeBatch:
        self.checkpoints.append(checkpoint)
        if self.page_hook is not None:
            await self.page_hook(source)
        return await super().changes(source, checkpoint)


class Outcome:
    """What one command left: its exit code, its stdout and its stderr."""

    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err

    @property
    def json(self) -> dict[str, Any]:
        found = json.loads(self.out)
        assert isinstance(found, dict)
        return found


def toml(value: object) -> str:
    """``value`` as an inline TOML value."""
    if isinstance(value, Mapping):
        inner = ", ".join(f"{json.dumps(key)} = {toml(each)}" for key, each in value.items())
        return "{" + inner + "}"
    if isinstance(value, list):
        return "[" + ", ".join(toml(each) for each in value) + "]"
    return json.dumps(value)


class Desk:
    """One test's database, settings, connector type and files."""

    def __init__(
        self,
        url: str,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        self.url = url
        self.tmp = tmp_path
        self.monkeypatch = monkeypatch
        self.capsys = capsys
        self.type = f"desk{next(_numbers)}"
        self.backend = FakeBackend()
        self.connector = DeskConnector(self.backend, self.type)
        connector_api.register(self.type, lambda: self.connector)
        self.secrets = tmp_path / "secrets"
        for key, value in database_fields(url, self.secrets).items():
            self.setting(key, str(value))
        self.files = itertools.count(1)

    def setting(self, name: str, value: str | None) -> None:
        key = f"BRAIN_{name.upper()}"
        if value is None:
            self.monkeypatch.delenv(key, raising=False)
        else:
            self.monkeypatch.setenv(key, value)

    @property
    def settings(self) -> Settings:
        return Settings()

    def secret(self, name: str, value: str) -> None:
        (self.secrets / name).write_text(value + "\n")

    def raw(self, data: bytes) -> str:
        path = self.tmp / f"definition-{next(self.files)}.toml"
        path.write_bytes(data)
        return str(path)

    def file(self, name: str = "wiki", config: object = None, **keys: object) -> str:
        """A definition file; ``connector_type`` is the test's own unless given."""
        fields = {"name": name, "connector_type": self.type, **keys}
        fields["config"] = {} if config is None else config
        text = "".join(f"{key} = {toml(value)}\n" for key, value in fields.items())
        return self.raw(text.encode())

    async def run(self, *argv: str) -> Outcome:
        self.capsys.readouterr()
        try:
            code = await asyncio.to_thread(entry.main, argv, connectors=())
        except SystemExit as exit_:  # argparse
            code = int(exit_.code or 0)
        out, err = self.capsys.readouterr()
        return Outcome(code, out, err)

    async def ok(self, *argv: str) -> dict[str, Any]:
        """The fields of a command that succeeds."""
        found = await self.run(*argv, "--json")
        assert found.code == 0, (found.out, found.err)
        return found.json

    async def refused(self, *argv: str) -> str:
        """The text of a command that is refused, and that changed no row of any table."""
        before = await self.everything()
        found = await self.run(*argv, "--json")
        assert found.code == 3, (found.code, found.out, found.err)
        assert await self.everything() == before
        return str(found.json["refused"])

    async def ready(self, name: str = "wiki", config: object = None, *, enable: bool = True) -> str:
        """A source whose references are bound, enabled unless told otherwise; its digest."""
        added = await self.ok("add", self.file(name, config))
        digest = str(added["digest"])
        if added["references"]:
            names = [each["name"] for each in added["references"]]
            await self.ok("bind", name, "--digest", digest, *bound(*names))
        if enable:
            await self.ok("enable", name)
        return digest

    async def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(query.encode(), params)
            return [] if cursor.description is None else [tuple(r) for r in await cursor.fetchall()]

    async def everything(self) -> dict[str, list[str]]:
        """Every row of every table of the schema, as text."""
        found: dict[str, list[str]] = {}
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            cursor = await conn.execute(
                "SELECT c.relname FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r', 'p') AND n.nspname = 'public' ORDER BY 1"
            )
            for (table,) in await cursor.fetchall():
                held = await conn.execute(
                    sql.SQL("SELECT t::text FROM {} t").format(sql.Identifier(table))
                )
                found[table] = sorted(row[0] for row in await held.fetchall())
        assert "sources" in found
        assert "jobs" in found
        return found

    async def source(self, name: str = "wiki") -> sources.Source:
        async with await psycopg.AsyncConnection.connect(self.url, autocommit=True) as conn:
            row = await sources.get_by_name(conn, name)
        assert row is not None
        return row

    async def digest(self, name: str = "wiki") -> str:
        row = await self.source(name)
        return config_digest(row.connector_type, row.config)

    async def insert_source(self, name: str, config: Mapping[str, Any]) -> UUID:
        """A disabled source written past the catalog's checks."""
        found = await self.rows(
            "INSERT INTO sources (name, connector_type, config, enabled) "
            "VALUES (%s, %s, %s, false) RETURNING id",
            name,
            self.type,
            json.dumps(config),
        )
        return UUID(str(found[0][0]))

    async def force_binding(self, name: str, *names: str) -> None:
        """A binding of the current configuration written past ``bind``'s checks."""
        row = await self.source(name)
        await self.rows(
            "INSERT INTO source_secret_bindings (source_id, config_digest, secret_names) "
            "VALUES (%s, %s, %s) ON CONFLICT (source_id) DO UPDATE SET "
            "config_digest = EXCLUDED.config_digest, secret_names = EXCLUDED.secret_names",
            row.id,
            config_digest(row.connector_type, row.config),
            list(names),
        )

    def add_item(self, name: str, content: bytes = b"text", *, public: bool = False) -> None:
        principal = "public" if public else f"{self.type}:group/readers"
        self.backend.add(name, f"docs/{name}.txt", content, principals=[principal])


def bound(*names: str) -> list[str]:
    return [part for name in names for part in ("--secret", name)]


def clear_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in [key for key in os.environ if key.startswith("BRAIN_") and "_TEST_" not in key]:
        monkeypatch.delenv(key)
