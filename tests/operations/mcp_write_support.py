"""A console with both doors for the tools that write (M13-17): the bench of the console's writes,
and calls of tools beside it, by the same app. Synthetic data only."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import pytest

from brain.operations import mcp_limits, mcp_turns
from tests.mcp.support import MODERN, Told
from tests.operations.console_write_support import Bench
from tests.operations.mcp_support import Server, identities, serving

WRITES = ("add_source", "edit_source", "disable_source", "sync_source", "unapprove_source")


def code(told: Told) -> str:
    """The code of a refusal of the route, or the whole fixed text of the server."""
    assert told.error, told.text
    if not told.text.startswith("{"):
        return told.text
    found: str = json.loads(told.text)["error"]["code"]
    return found


@dataclass
class Doors:
    """One app: ``bench`` sends requests of the console, :meth:`call` calls a tool."""

    bench: Bench
    server: Server

    async def call(self, tool: str, *, mode: str = MODERN, **arguments: Any) -> Told:
        return await self.server.call(tool, arguments, mode=mode)

    async def ok(self, tool: str, **arguments: Any) -> dict[str, Any]:
        told = await self.call(tool, **arguments)
        assert not told.error, told.text
        found: dict[str, Any] = json.loads(told.text)
        return found

    async def refused(self, tool: str, **arguments: Any) -> str:
        """The code of a refusal that changed no row of any table, and no file."""
        before = await self.bench.everything(), self.bench.files()
        told = await self.call(tool, **arguments)
        assert (await self.bench.everything(), self.bench.files()) == before, told.text
        return code(told)

    async def add(self, name: str = "draft", config: Any = None, **keys: Any) -> dict[str, Any]:
        found = await self.ok("add_source", **self.bench.definition(name, config, **keys))
        source: dict[str, Any] = found["source"]
        return source

    async def edit(self, source: dict[str, Any], config: Any, **keys: Any) -> Told:
        """Settings in the place of those of ``source`` as it was read."""
        arguments = self.bench.edit_by_a_client(source, config, **keys)
        return await self.call("edit_source", source=source["id"], **arguments)

    async def one(self, tool: str, source: dict[str, Any]) -> dict[str, Any]:
        """The answer of a tool that takes a source alone."""
        return await self.ok(tool, source=source["id"])

    async def row(self, source: dict[str, Any]) -> tuple[Any, ...]:
        """The whole row and its binding, as text."""
        (found,) = await self.bench.rows(
            "SELECT s::text, (SELECT b::text FROM source_secret_bindings AS b "
            "WHERE b.source_id = s.id) FROM sources AS s WHERE id = %s",
            UUID(source["id"]),
        )
        return found


@asynccontextmanager
async def doors(
    bench: Bench, *, limits: bool = False, turns: bool = True, **changes: Any
) -> AsyncIterator[Doors]:
    """The app of ``bench`` with the MCP server, started. Without the ``limits`` in time, which a
    test of something else would meet on a fast machine alone. With them what was counted stays
    counted to the end of the test, however slow the machine is. Without ``turns`` two calls work
    at once, as those of two processes do while a new version of the console starts."""
    await identities(bench.conn)
    waits = {"operator_timeout_seconds": 120}  # the most: a test holds what a request waits for
    used = {**bench.changes, **waits, "connector_types": [bench.type], **changes}
    with pytest.MonkeyPatch.context() as patched:  # they are read when the app is built
        if not limits:
            for name in ("CALLS_A_MINUTE", "WRITES_A_MINUTE", "ADDED_AN_HOUR"):
                patched.setattr(mcp_limits, name, 10_000)
        for name in ("MINUTE", "HOUR"):
            patched.setattr(mcp_limits, name, 1e6)
        if not turns:
            patched.setattr(mcp_turns.Turns, "turn", lambda _: nullcontext())
        async with serving(bench.url, **used) as server:
            yield Doors(replace(bench, console=server.console), server)
