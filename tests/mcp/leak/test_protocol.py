"""What the protocol answers beside a route's answer (M10-8 decision 2, criteria 2, 3, 5 and 6):
its constants, its errors, and the refusals of ``brain.mcp`` itself. Real PostgreSQL, OpenSearch,
Zoekt and S3. SYNTHETIC DATA ONLY.
"""

from __future__ import annotations

import ast
import json
from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest

from tests.api.leak.oracle import ASKED, Watch, every_log, missing
from tests.api.leak.surface import Run, read, search
from tests.api.leak.target import CHANGES, EVERYONE, EXTRA, SERVED, add_target, groups
from tests.api.leak.test_between_requests import CARL
from tests.api.leak.test_state import KEPT
from tests.api.leak.world import NEVER, ApiLeakWorld
from tests.api.run_support import connections_to
from tests.api.test_api_rules import API_ROOT, storage
from tests.mcp.leak.surface import McpApp, Rpc, by, call, rpc, tool_text
from tests.mcp.support import LEGACY, MODERN, MODES
from tests.search.leak.canaries import WORD
from tests.search.support import ALICE

pytestmark = pytest.mark.anyio

MCP_ROOT = API_ROOT.parent / "mcp"
CLIENT: dict[str, Any] = {
    "protocolVersion": LEGACY,
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "0"},
}
CONSTANTS = {
    MODERN: [rpc("tools/list"), rpc("server/discover")],
    LEGACY: [rpc("tools/list"), rpc("initialize", **CLIENT), rpc("ping")],
}


async def test_the_constants_are_the_same_for_everybody(leak: ApiLeakWorld, app: McpApp) -> None:
    """Criterion 6: ``tools/list``, ``initialize`` and what else needs no run, for a user, another,
    a service and a token that nobody issued, in every state of the catalog and without it, each
    time after a search that found what there was to find."""
    runs = (EVERYONE, CARL, SERVED, Run("nobody", credential="no-such"), EVERYONE.over(leak.main))
    first: dict[tuple[str, Rpc], Any] = {}
    with every_log() as log:

        async def ask(state: str) -> None:
            assert (await app.surface.ask(EVERYONE, search(WORD))).status in (200, 503)
            spent = app.spent()
            for mode, asked in CONSTANTS.items():
                watch = Watch(by(app.mcp, "header", mode=mode), log)
                watch.marks = marks
                for run in runs:
                    for question in asked:
                        answer = (await watch.ask(run, question)).answer
                        assert answer.status == 200, (state, question)
                        assert answer == first.setdefault((mode, question), answer), (state, run)
            assert app.spent() == spent

        marks = {}
        await ask("the visible part alone")
        target = await add_target(leak)
        marks = await leak.marks()
        groups(app, ALICE, EXTRA)
        await ask("one may see the item")
        await target.revoke()
        await ask("nobody may")
        for name, change in CHANGES.items():
            await target.sql(change.hide, target.asset)
            await ask(name)
            await target.sql(change.show, target.asset)
        await leak.both.world.execute("UPDATE sources SET enabled = false")
        await ask("every source disabled")
        app.reads.configure(connections=connections_to("host=127.0.0.1 port=1 connect_timeout=1"))
        await ask("no database")
    assert len(first) == sum(map(len, CONSTANTS.values()))


def refused_calls(asset: UUID, main: UUID, mode: str) -> list[Rpc]:
    """Calls that ``brain.mcp`` or the SDK refuses, each naming ``asset``: nothing is asked."""
    text, scope = str(asset), [str(main)]
    calls = [
        *[
            call(name, asset, **wrong)
            for name in ("read", "related")
            for wrong in (
                {"limit": "1"},
                {"limit": 1.0},
                {"user": "alice"},
                {"sources": "x"},
                {"sources": ["x"]},
                {"sources": [str(NEVER)]},  # not in the header of the run
                {"sources": [*scope, str(NEVER)]},
            )
        ],
        call("read", asset, range=5),
        call("related", asset, types=["uses,defines"]),
        call("read", None, asset=[text]),
        call("read", None, asset=f"{text}/"),
        call("search", asset, query="zebra"),
        call("search", None, query="zebra", sources=[text]),
        call(text, None),
        call("write", asset),
        rpc("tools/call", None, "read", name="read", arguments=[text]),
        rpc("tools/call", None, "read", name="read", arguments=text),
        rpc("tools/call", None, "read", arguments={"asset": text}),
        rpc("resources/read", None, text, uri=f"brain://{text}"),
        rpc("resources/list"),
        rpc("prompts/get", None, text, name=text, arguments={}),
        rpc("completion/complete", ref={"type": "ref/prompt", "name": text}, argument={}),
        rpc("tools/list", cursor=text),
        rpc(text),
    ]
    if mode == MODERN:  # its header names the tool too, and the two must agree
        calls.append(rpc("tools/call", None, "search", name="read", arguments={"asset": text}))
    return [replace(each, item=asset) for each in calls]


async def test_a_protocol_error_says_nothing_of_the_item(leak: ApiLeakWorld, app: McpApp) -> None:
    """Criteria 2 and 3: a refusal or an error is the same for a hidden, a visible and a missing
    item, but for the id that the caller sent, and costs no connection."""
    target = await add_target(leak)
    items = (NEVER, target.asset, leak.visible[0])
    run = EVERYONE.over(leak.main)
    marks = await leak.marks()
    del marks[target.asset]  # the caller's own word, which an error may repeat
    with every_log() as log:
        for mode in MODES:
            watch = Watch(by(app.mcp, "header", mode=mode), log)
            watch.marks = marks
            spent, details = app.spent(), set()
            for asked in zip(
                *(refused_calls(item, leak.main, mode) for item in items), strict=True
            ):
                seen = [await watch.ask(run, one) for one in asked]
                told = [
                    (
                        one.answer.status,
                        one.answer.body.replace(str(question.item).encode(), ASKED.encode()),
                        one.lines,
                    )
                    for one, question in zip(seen, asked, strict=True)
                ]
                assert told[0] == told[1] == told[2], (mode, asked[1])
                details.add(detail(seen[0].answer.body, mode))
            assert app.spent() == spent
            assert details >= {
                "invalid_request",
                "invalid_sources",
                "not_found",
                "sources_not_in_run",
                "unknown_tool",
                "a protocol error",
            }
        # The refusal of a malformed id is the one of a hidden item.
        watch = Watch(app.mcp, log)
        seen = [await watch.ask(run, read(item)) for item in ("not-an-id", target.asset, NEVER)]
        assert missing(seen[0])
        assert len({one.answer for one in seen}) == 1


def detail(body: bytes, mode: str) -> str:
    if "result" not in json.loads(body):
        return "a protocol error"
    text, error = tool_text(body, mode) if b'"content"' in body else ("a list", False)
    assert error or text == "a list", body
    return text


def late(name: str, text: str) -> list[str]:
    """The attributes that an instance gets or changes after it was made."""
    return [
        f"{name}:{node.lineno}"
        for made in ast.walk(ast.parse(text))
        if isinstance(made, (ast.FunctionDef, ast.AsyncFunctionDef)) and made.name != "__init__"
        for node in ast.walk(made)
        if isinstance(node, ast.Attribute)
        and isinstance(node.ctx, (ast.Store, ast.Del))
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ]


def test_no_module_of_the_server_keeps_anything() -> None:
    """Criterion 5: the rule of the read API's modules (M10-6 decision 7) holds for ``brain.mcp``
    too: no caching decorator, no container that code changes, nothing on an app's state. And no
    instance is given an attribute after it was made."""
    modules = sorted(MCP_ROOT.rglob("*.py"))
    assert {"server.py", "edge.py", "inner_call.py"} <= {path.name for path in modules}
    texts = {path.name: path.read_text() for path in modules}
    found = [one for name, text in texts.items() for one in storage(name, text)]
    # The closures of one request count it with ``nonlocal``: they end with the request.
    assert [one for one in found if not one.endswith("global or nonlocal")] == []
    trees = [node for text in texts.values() for node in ast.walk(ast.parse(text))]
    assert not [node for node in trees if isinstance(node, ast.Global)]
    assert [one for name, text in texts.items() for one in late(name, text)] == []
    assert late("new.py", "class A:\n def f(self, x):\n  self._kept = {**self._kept, x: 1}\n")
    assert all(storage("server.py", text) for text in KEPT.values())
