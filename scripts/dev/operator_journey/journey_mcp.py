"""The MCP library's own client over HTTP from outside the containers, for the two servers of the
stack (``docs/work/M13-24.md`` decision 2). The token comes from its file at each call. A client
that is told to wait waits: a limit is an answer that is obeyed."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx2
from console_stack import Failed, need
from mcp.client.streamable_http import streamable_http_client

from mcp import Client

OPERATOR = "http://127.0.0.1:8082/mcp"
READERS = "http://127.0.0.1:8001/mcp"


def _limited(text: str) -> int:
    """The seconds to wait, when the refusal says that the calls are too many."""
    if not text.startswith("{"):  # a read says it in a line, a write as an error
        line = re.fullmatch(r"rate_limited (\d+)", text)
        return int(line[1]) if line else 0
    error = json.loads(text).get("error", {})
    return int(error.get("retry_after") or 60) if error.get("code") == "rate_limited" else 0


class Mcp:
    def __init__(self, url: str, token_file: Path) -> None:
        self.url, self.token_file = url, token_file
        self.answers: list[str] = []  # every text that came back, for the search for leaks
        self.waited = 0.0

    def token(self) -> str:
        return self.token_file.read_text().strip()

    async def _with[T](self, act: Callable[[Client], Any]) -> T:
        headers = {"Authorization": f"Bearer {self.token()}"}
        wire = httpx2.AsyncClient(headers=headers, timeout=150, trust_env=False)
        async with wire, Client(streamable_http_client(self.url, http_client=wire)) as client:
            found: T = await act(client)
            return found

    def tools(self) -> str:
        async def act(client: Client) -> str:
            listed = await client.list_tools()
            return json.dumps([tool.model_dump(mode="json") for tool in listed.tools])

        text: str = asyncio.run(self._with(act))
        self.answers.append(text)
        return text

    def call(self, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        """Whether it was refused, and the text. A limit of the minute is waited for."""

        async def act(client: Client) -> tuple[bool, str]:
            answer = await client.call_tool(name, arguments)
            return bool(answer.is_error), str(getattr(answer.content[0], "text", ""))

        for _ in range(4):
            answer: tuple[bool, str] = asyncio.run(self._with(act))
            refused, text = answer
            self.answers.append(text)
            wait = _limited(text) if refused else 0
            if not wait:
                return refused, text
            self.waited += wait
            time.sleep(wait)
        raise Failed(f"{name} stays limited")

    def ask(self, tool: str, /, **arguments: Any) -> dict[str, Any]:
        """The answer of a call that is not refused."""
        refused, text = self.call(tool, arguments)
        need(not refused, f"{tool} is refused: {text[:300]}")
        found: dict[str, Any] = json.loads(text)
        return found
