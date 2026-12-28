"""Requests over MCP in the console's process (``docs/work/M13-29.md`` criteria 1, 6 and 7): real
processes, sockets, token files and database, the SDK's own client, a kill at a barrier and an
orderly stop. What needs a time that goes on is in ``tests/operations/test_request_performer.py``.
Synthetic data only."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from mcp.client.streamable_http import streamable_http_client

from mcp import Client
from tests.mcp.support import LEGACY, MODERN
from tests.operations.request_tool_support import sent_for
from tests.worker.console_process import API, ENTERED, ConsoleProcess, Site, started, stated, until
from tests.worker.test_console_end import orderly
from tests.worker.test_console_mcp import ask, site, token

__all__ = ["site", "token"]
Json = dict[str, Any]


def call(process: ConsoleProcess, token: str, name: str, /, **arguments: Any) -> Json:
    """The answer of the route behind the tool."""
    response = ask(process, token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result["isError"], result
    found: Json = json.loads(result["content"][0]["text"])
    return found


def asked(process: ConsoleProcess, token: str, source: Json) -> int:
    about = {"source": source["id"], "expected_digest": source["settings_digest"]}
    number: int = call(process, token, "test_source", **about)["request"]["number"]
    return number


def decided(process: ConsoleProcess, number: int, action: str) -> httpx.Response:
    """A person confirms or rejects what the console shows of the request (M13-18)."""
    path = f"/api/requests/{number}"
    shown = process.send("GET", path).json()["request"]
    body = {} if action == "reject" else sent_for(shown)
    return process.send("POST", f"{path}/{action}", body)


def ended(process: ConsoleProcess, token: str, number: int) -> Json:
    def looked() -> Json | None:
        found: Json = call(process, token, "get_request", number=number)["request"]
        return None if found["state"] in ("queued", "running") else found

    found: Json = until(looked)
    return found


def row(site: Site, number: int) -> tuple[str, str | None]:
    query = "SELECT state, failed_code FROM operator_requests WHERE number = %s"
    ((state, code),) = site.sql(query, number)
    return state, code


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("client_mode", "version"), [("auto", MODERN), ("legacy", LEGACY)], ids=["modern", "legacy"]
)
async def test_the_sdks_client_tests_a_source(
    site: Site, token: str, client_mode: Any, version: str
) -> None:
    with started(site) as process:
        source = process.add(ENTERED)
        path = f"{API}/{source['id']}"
        stored = process.send(*process.storing(source))
        assert stored.status_code == 200
        source = stored.json()["source"]  # what is approved is what is stored now
        digest = {"expected_digest": source["settings_digest"]}
        approved = {**stated(source), "references": ["console:token"]}
        assert process.send("POST", f"{path}/approve", approved).status_code == 200
        async with (
            httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as wire,
            Client(
                streamable_http_client(f"http://127.0.0.1:{site.mcp_port}/mcp", http_client=wire),
                mode=client_mode,
            ) as mcp,
        ):
            assert mcp.protocol_version == version

            async def answer(tool: str, *, error: bool = False, **arguments: Any) -> Json:
                result = await mcp.call_tool(tool, arguments)
                assert bool(result.is_error) is error, result
                (content,) = result.content
                assert content.type == "text"
                found: Json = json.loads(content.text)
                return found["error"] if error else found

            given = await answer("test_source", source=source["id"], **digest, sample=1)
            number = given["request"]["number"]
            done = ended(process, token, number)
            assert (await answer("get_request", number=number))["request"] == done
            (step,) = done["result"]["steps"]
            assert (done["state"], step["outcome"], step["report"]["passed"]) == (
                *("done", "done"),
                True,
            )
            assert step["report"]["sampled"] == 1
            (listed,) = (await answer("list_requests", state="done"))["requests"]
            assert listed == {key: done[key] for key in listed}
            refused = await answer("withdraw_request", error=True, number=number)
            assert refused["code"] == "already_decided"
            drafted = await answer(
                "add_source", name="drafted", connector_type=source["connector_type"], settings={}
            )
            about = {
                "source": drafted["source"]["id"],
                "expected_digest": drafted["source"]["settings_digest"],
            }
            # Nobody has confirmed these settings: a person decides first (M13-18).
            given = await answer("test_source", **about)
            waits, number = given["request"], given["request"]["number"]
            assert waits["state"] == "waiting"
            assert decided(process, number, "confirm").status_code == 202
            done = ended(process, token, number)
            (step,) = done["result"]["steps"]
            assert (done["state"], step["report"]["passed"]) == ("done", True)
            assert (await answer("get_request", number=number))["request"] == done
        process.stop(signal.SIGTERM)
        orderly(process)


def test_a_process_killed_before_it_begins_leaves_the_request(site: Site, token: str) -> None:
    with started(site, "no-request") as process:
        process.heard("take")
        source = process.add({})
        number = asked(process, token, source)
        assert row(site, number) == ("queued", None)
    with started(site) as process:
        assert ended(process, token, number)["state"] == "done"
        records = [each for each in process.records() if each["msg"] == "operator request"]
        assert [each["event"] for each in records] == ["started", "step", "ended"]


def test_a_process_killed_during_a_test_leaves_it_lost(
    site: Site, token: str, tmp_path: Path
) -> None:
    config = {"do": "once", "mark": str(tmp_path / "canary-mark")}
    with started(site) as process:
        source = process.add(config)
        number = asked(process, token, source)
        process.heard("once")
        process.child.kill()
        process.child.wait(30)
    assert row(site, number) == ("running", None)
    with started(site) as process:
        assert call(process, token, "get_request", number=number)["request"]["state"] == "running"
        site.sql(
            "UPDATE operator_requests SET lease_until = now() - interval '1 second' "
            "WHERE number = %s",
            number,
        )
        found = call(process, token, "get_request", number=number)
        assert (found["request"]["state"], found["request"]["result"]) == ("lost", None)
        assert "Nobody knows" in found["message"]
        again = asked(process, token, source)
        assert ended(process, token, again)["state"] == "done"
        assert row(site, number) == ("running", None)  # nobody takes it again
        numbers = {
            each["number"] for each in process.records() if each["msg"] == "operator request"
        }
        assert numbers == {again}


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_an_orderly_stop_ends_a_test_and_says_so(
    site: Site, token: str, tmp_path: Path, number: int
) -> None:
    """Of two sources: the test at work is stopped, and what waits stays for the next process."""
    with started(site) as process:
        first = process.add({"do": "once", "mark": str(tmp_path / "canary-mark")})
        second = process.add({}, name="canary-second")
        stopped = asked(process, token, first)
        process.heard("once")
        waits = asked(process, token, second)
        process.stop(number)
        orderly(process)
        assert process.last()["tasks"] == 0
    assert row(site, stopped) == ("failed", "stopped")
    assert row(site, waits) == ("queued", None)
    others = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
    until(lambda: site.sql(others) == [(1,)])
    with started(site) as process:
        assert ended(process, token, waits)["state"] == "done"


def test_a_connector_that_never_ends_does_not_keep_the_process(site: Site, token: str) -> None:
    with started(site) as process:
        number = asked(process, token, process.add({"do": "ignore"}))
        process.heard("ignore")
        process.stop(signal.SIGTERM)
        code, took = process.ended()
        assert (code, took < 10) == (0, True), process.shown()
    assert row(site, number) == ("running", None)  # and it is lost when its lease is over
