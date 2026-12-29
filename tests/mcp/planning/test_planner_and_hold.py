"""The scripted planner's rule, and the log and the token file of the held world (M10-9), without
a service. Synthetic data only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.mcp.planning.hold import _private, logged
from tests.mcp.planning.planner import plan

pytestmark = pytest.mark.anyio

TEXT = "Prune the quince in late winter.\nKeep the medlar in a cool place.\n"


def _item(name: str) -> dict[str, Any]:
    cited = {"link": f"https://example.test/{name}", "revision": f"r-{name}", "anchor": None}
    return {"asset": name, "title": name, "path": name, "content": TEXT, "citation": cited}


async def test_the_planner_cites_only_what_it_read() -> None:
    read: set[str] = set()

    async def call(name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
        if name == "search":
            return False, json.dumps({"results": [_item(n) for n in ("a", "b", "c", "d")]})
        if name == "related":
            edge = {"subject": "a", "object": "e", "predicate": "links_to"}
            return False, json.dumps({"results": [_item("e")], "edges": [edge]})
        read.add(arguments["asset"])
        return False, json.dumps({"results": [_item(arguments["asset"])], "next": None})

    made = await plan(call, "Keep fruit.", ["fruit"], "planner")
    cited = [one["asset"] for step in made.data["steps"] for one in step["citations"]]
    assert cited == ["a", "b", "e"]
    assert set(cited) <= read
    assert made.from_related == ["e"]


async def test_every_tool_call_is_logged_with_its_arguments() -> None:
    noted: list[dict[str, Any]] = []
    asked = {"name": "search", "arguments": {"query": "medlar"}}
    body = json.dumps({"method": "tools/call", "params": asked}).encode()
    received: list[bytes] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        while True:
            message = await receive()
            received.append(message["body"])
            if not message["more_body"]:
                return

    pieces = [(body[:10], True), (body[10:], False)]
    messages = iter({"type": "http.request", "body": b, "more_body": m} for b, m in pieces)

    async def receive() -> Any:
        return next(messages)

    async def send(message: Any) -> None:
        raise AssertionError(message)

    await logged(app, noted.append)({"type": "http"}, receive, send)
    assert noted == [asked]
    assert b"".join(received) == body


async def test_the_token_file_is_the_owners_alone(tmp_path: Path) -> None:
    _private(tmp_path / "token", "synthetic")
    assert (tmp_path / "token").stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        _private(tmp_path / "token", "synthetic")
