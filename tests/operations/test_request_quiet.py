"""What the requests never show, and the records they leave (``docs/work/M13-29.md`` decision 8,
criterion 11). Canaries only, all synthetic."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from brain.core.connector_api import ConnectorError, Source
from brain.operations import request_steps
from brain.operations.operator_access import MCP_NAME
from tests.core.operator_request_support import put
from tests.mcp.support import Told
from tests.operations.console_write_support import make_bench, stated
from tests.operations.mcp_support import Answered
from tests.operations.request_tool_support import Rig, requests
from tests.operations.support import AConn
from tests.operations.test_console_write_leaks import Records, capture
from tests.operations.test_leaks import canary, held_texts, leaked
from tests.operations.test_request_performer import about

pytestmark = pytest.mark.anyio
__all__ = ["capture"]

REQUEST = "operator request"


def told(records: Records) -> list[dict[str, Any]]:
    """The records about requests, oldest first; then forgets them."""
    found = [
        record.__dict__["fields"] for record in records.records if record.getMessage() == REQUEST
    ]
    records.records.clear()
    return found


async def test_no_canary_leaves(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = {"name": canary(), "setting": canary()}
    keys = ("credential", "error", "crash", "digest", "key", "text", "directory", "away")
    hidden = {key: canary() for key in keys}
    base = tmp_path / hidden["directory"]
    base.mkdir()
    bench = await make_bench(db_url, aconn, base)
    settings = {"credential_ref": "console:token", "base_url": shown["setting"]}
    source = await bench.add(shown["name"], settings)
    credential = {**stated(source), "value": hidden["credential"]}
    entered = await bench.ok("PUT", f"/{source['id']}/credentials/token", credential)
    source = await bench.approve(entered["source"])

    async def fails(_: Source) -> None:
        raise ConnectorError(hidden["error"])

    async def crashes(*_: Any, **__: Any) -> Any:
        raise RuntimeError(hidden["crash"])

    async def is_away(*_: Any) -> Any:
        raise OSError(hidden["away"])

    good: list[Answered] = []
    refused: list[Told | bytes] = []
    async with requests(bench) as rig:
        hidden["token"] = rig.server.token()

        async def ended() -> dict[str, Any]:
            found = await rig.ended(await rig.ask(source))
            good.extend(rig.server.answered)
            return found

        assert (await ended())["state"] == "done"
        assert bench.connector.read == [hidden["credential"]]  # the control
        bench.connector.hook = fails
        assert (await ended())["failed_code"] == "test_failed"
        monkeypatch.setattr(request_steps, "dry_run", crashes)
        found = await ended()
        assert (found["failed_code"], found["result"]["steps"][0]["report"]) == (
            *("error", {"error_class": "RuntimeError"}),
        )
        monkeypatch.setattr(request_steps, "locked_source", is_away)
        assert (await ended())["failed_code"] == "unavailable"
        await rig.ok("list_requests")
        good.extend(rig.server.answered)

        wrong = {**rig.about(source), "expected_digest": hidden["digest"]}
        refused.append(await rig.tool("test_source", **wrong))
        refused.append(await rig.tool("test_source", **wrong, **{hidden["key"]: hidden["text"]}))
        refused.append(await rig.tool("list_requests", state=hidden["text"]))
        step = {"action": hidden["text"], hidden["key"]: hidden["text"]}
        for body in (
            {**rig.about(source), "steps": [step]},
            {**rig.about(source), "steps": hidden["text"]},
            {**rig.about(source), hidden["key"]: hidden["text"], "steps": []},
            {**rig.about(source), "source": hidden["text"], "steps": []},
        ):
            refused.append(
                (await rig.through("POST", "/api/requests", json.dumps(body).encode()))[1]
            )
        for path in (f"?state={hidden['text']}", f"?{hidden['key']}=1", f"/{hidden['text']}"):
            refused.append((await rig.page("GET", f"/api/requests{path}")).content)
        held = held_texts(rig.server.app)

    marks = [*shown.values(), *hidden.values(), source["settings_digest"]]
    bodies = [each.body.decode() for each in good]
    assert leaked(list(hidden.values()), bodies) == []
    for text in bodies:  # no value in a sentence or a code
        answer = json.loads(text)
        request = answer.get("request", {})
        assert leaked(marks, [str(answer.get("message")), str(request.get("failed_code"))]) == []
        if request:
            assert leaked(marks, [json.dumps(request["result"])]) == []
    assert (
        leaked(marks, [each.decode() if isinstance(each, bytes) else each.text for each in refused])
        == []
    )
    assert any("RuntimeError" in text for text in capture.texts)  # the controls
    assert any("test_failed" in text for text in capture.texts)
    assert leaked(marks, capture.texts) == []
    assert leaked(marks, held) == []
    stored = [text for rows in (await bench.everything()).values() for text in rows]
    assert leaked(list(hidden.values()), stored) == []
    assert leaked(list(shown.values()), stored) == list(shown.values())


async def test_the_records_of_a_request(
    db_url: str, aconn: AConn, tmp_path: Path, capture: Records
) -> None:
    bench = await make_bench(db_url, aconn, tmp_path)
    source = await bench.add("wiki", {})
    async with requests(bench) as rig:
        number = await rig.ask(source)
        await rig.ended(number)
        await rig.idle()
        same = {"number": number, "actions": ["test"], "source_id": source["id"], "channel": "mcp"}
        performer = {**same, "performer": "console", "code": None}
        assert told(capture) == [
            {"event": "asked", **same, "operator": MCP_NAME},
            {"event": "started", **performer},
            {"event": "step", **same, "operator": MCP_NAME},
            {"event": "ended", **performer},
        ]
        # A step that never began has no record; the end of its request has the code.
        gone = await put(bench.conn, "queued", **about({**source, "id": str(await other(rig))}))
        rig.time.go_on(30)
        await rig.ended(gone)
        await rig.idle()
        events = [(each["event"], each.get("code")) for each in told(capture)]
        assert events == [("started", None), ("ended", "removed")]
        waits = await put(bench.conn, "waiting", **{**about(source), "needs_person": True})
        await rig.ok("withdraw_request", number=waits)
        assert told(capture) == [
            {"event": "withdrawn", **same, "number": waits, "operator": MCP_NAME}
        ]
        await rig.refused("withdraw_request", number=waits)
        await rig.refused("test_source", **{**rig.about(source), "source": str(uuid4())})
        assert told(capture) == []


async def other(rig: Rig) -> str:
    """The id of a source that was removed."""
    source = await rig.bench.add("gone", {})
    await rig.bench.ok("DELETE", f"/{source['id']}")
    return str(source["id"])
