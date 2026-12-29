"""The world over the public corpus, held open on loopback until it is stopped
(``docs/work/M10-9.md`` decision 4; ``docs/developer-commands.md``).

``python -m tests.mcp.planning.hold DIR`` needs the ``BRAIN_TEST_*`` services. It syncs the five
sources, serves MCP and writes to ``DIR``: ``token`` (the caller's token, mode 0600),
``calls.jsonl`` (one line for each tool call: name and arguments) and, when it is ready, ``url``.
Stop it with SIGTERM or Ctrl+C; it then removes ``token`` and ``url``."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.mcp.server import create_mcp_app
from tests.evaluation.public_world import World, public_world
from tests.mcp.support import listening

SOURCES: Final = ("web", "files", "github", "confluence", "jira")
HOURS: Final = 6  # the token's life, and the longest the world is held

Record = Callable[[dict[str, Any]], None]


def _tool_calls(body: bytes) -> list[dict[str, Any]]:
    try:
        message = json.loads(body)
    except ValueError:
        return []
    if not isinstance(message, dict) or message.get("method") != "tools/call":
        return []
    params = message.get("params") or {}
    return [{"name": params.get("name"), "arguments": params.get("arguments") or {}}]


def logged(app: ASGIApp, record: Record) -> ASGIApp:
    """``app``, with ``record`` given the name and arguments of every tool call, as it arrives."""

    async def seen(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        body = bytearray()

        async def noted() -> Message:
            message = await receive()
            if message["type"] == "http.request":
                body.extend(message.get("body", b""))
                if not message.get("more_body", False):
                    for one in _tool_calls(bytes(body)):
                        record(one)
            return message

        await app(scope, noted, send)

    return seen


@asynccontextmanager
async def served(world: World, record: Record) -> AsyncIterator[str]:
    """The address of an MCP server over ``world``. It runs the lifespan of the world's app a
    second time, which gives that app a pool and clients of this server's own: use the world's read
    API listener (``world.address``) no more after it."""
    app = create_mcp_app(world.settings, world.app)
    async with app.lifespan_context(app), listening(logged(app, record)) as url:
        yield url


def _private(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as file:
        file.write(text)


async def hold(directory: Path, caller: str) -> None:
    stop = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stop.set)
    patch = pytest.MonkeyPatch()
    log = directory / "calls.jsonl"

    def record(one: dict[str, Any]) -> None:
        with log.open("a", encoding="utf-8") as file:
            file.write(json.dumps(one, ensure_ascii=False) + "\n")

    try:
        async with public_world(patch) as world:
            await world.sync(*SOURCES)
            token = world.authenticator.issue("user", caller, timedelta(hours=HOURS))
            async with served(world, record) as url:
                try:
                    _private(directory / "token", token)
                    _private(directory / "url", url)
                    print("ready", url, flush=True)
                    async with asyncio.timeout(HOURS * 3600):
                        await stop.wait()
                finally:
                    for name in ("token", "url"):
                        (directory / name).unlink(missing_ok=True)
    finally:
        patch.undo()


def main() -> None:
    parser = argparse.ArgumentParser(description="hold the public corpus open over MCP")
    parser.add_argument("directory", type=Path, help="an existing directory of your own")
    parser.add_argument("--caller", choices=("planner", "intern"), default="planner")
    args = parser.parse_args()
    asyncio.run(hold(args.directory, args.caller))


if __name__ == "__main__":
    main()
