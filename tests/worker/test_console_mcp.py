"""The operator MCP server in the console's process (``docs/work/M13-15.md`` criteria 1, 3, 5 and
9): real processes, sockets, token files and database, and the SDK's own client in both protocol
modes. Synthetic data only."""

from __future__ import annotations

import json
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import httpx2
import psycopg
import pytest
from mcp.client.streamable_http import streamable_http_client

from mcp import Client
from tests.mcp.support import LEGACY, MODERN, MODES, message, protocol_headers
from tests.worker.console_process import API, REPO, ConsoleProcess, Site, started, until

UNAUTHORIZED = {"detail": "invalid_credentials"}
TOOLS = [
    *("list_sources", "get_source", "get_metrics", "list_gaps", "list_collections"),
    *("get_collection", "get_operator", "check_database_roles", "list_stalls"),
    *("check_source", "add_source", "edit_source", "disable_source", "sync_source"),
    *("unapprove_source", "test_source", "set_up_source", "list_requests", "get_request"),
    "withdraw_request",
    *("remove_source", "retire_collection", "reinstate_collection", "change_operator"),
    *("list_service_identities", "get_service_identity", "disable_service_identity"),
    *("set_identity_sources", "set_identity_principals", "change_service_identity"),
    *("reindex_source", "check_index", "count_purge", "count_revisions"),
    *("remove_revisions", "check_content_store", "ensure_bucket"),
    *("rebuild_index", "purge", "repair_content_store"),
]


@pytest.fixture
def site(own_database_url: str, tmp_path: Path) -> Site:
    """The console, with its identity."""
    found = Site(own_database_url, tmp_path)
    found.identity()
    return found


@pytest.fixture
def token(site: Site) -> str:
    return site.serve_mcp()


def ask(
    process: ConsoleProcess, token: str, method: str, params: Any = None, mode: str = MODERN
) -> httpx.Response:
    headers = dict(protocol_headers(method, (params or {}).get("name"), mode))
    headers["Authorization"] = f"Bearer {token}"
    return process.mcp("POST", "/mcp", message(method, params, mode), headers=headers)


# --- criterion 1: the SDK's own client ------------------------------------------------------------


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("client_mode", "version"), [("auto", MODERN), ("legacy", LEGACY)], ids=["modern", "legacy"]
)
async def test_the_sdks_client_operates(
    site: Site, token: str, client_mode: Any, version: str
) -> None:
    with started(site) as process:
        for number in range(3):
            process.add({"note": "canary-note", "n": number}, name=f"canary-{number}")
        listed = process.send("GET", API).json()["sources"]
        headers = {"Authorization": f"Bearer {token}"}
        url = f"http://127.0.0.1:{site.mcp_port}/mcp"
        async with (
            httpx2.AsyncClient(headers=headers) as wire,
            Client(streamable_http_client(url, http_client=wire), mode=client_mode) as mcp,
        ):
            assert mcp.protocol_version == version
            assert mcp.server_info is not None
            assert mcp.server_info.name == "the-brain-operator"
            assert "Never put a password" in (mcp.instructions or "")
            assert [tool.name for tool in (await mcp.list_tools()).tools] == TOOLS

            async def call(name: str, /, **arguments: Any) -> str:
                result = await mcp.call_tool(name, arguments)
                (content,) = result.content
                assert content.type == "text"
                assert not result.is_error, content.text
                return content.text

            page = json.loads(await call("list_sources", limit=2))
            names = [each["name"] for each in page["sources"]]
            page = json.loads(await call("list_sources", limit=2, after=page["next"]))
            names += [each["name"] for each in page["sources"]]
            assert page["next"] is None
            assert names == [each["name"] for each in listed] == [f"canary-{n}" for n in range(3)]
            for each in listed:
                direct = process.send("GET", f"{API}/{each['id']}").json()
                shown = json.loads(await call("get_source", source=each["id"]))
                assert shown["source"] == direct["source"]
            assert (await call("get_metrics", names=["brain_sources"])).startswith("# HELP brain_s")
            page = json.loads(await call("list_gaps", only_gaps=True, timeout_seconds=60, limit=2))
            assert [each["name"] for each in page["sources"]] == names[:2]
            page = json.loads(await call("list_gaps", after=page["next"]))
            assert [each["name"] for each in page["sources"]] == names[2:]
            source = listed[0]["id"]
            empty: dict[str, Any] = {"collections": [], "next": None}
            assert json.loads(await call("list_collections", source=source)) == empty
            assert json.loads(await call("list_stalls")) == {"stalls": [], "next": None}
            assert json.loads(await call("get_operator", name="operator-mcp"))["listed"] is True
            missing = json.loads(await call("check_database_roles", prefix="nobody"))
            assert missing["total"] == len(missing["differences"]) == 6
            wrong = await mcp.call_tool(
                "get_collection", {"source": source, "collection": "canary/\n\u00e9"}
            )
            assert wrong.is_error
            (content,) = wrong.content
            assert content.type == "text"
            assert json.loads(content.text)["error"]["field"] == "collection"

            # The tools that write (docs/work/M13-17.md criterion 1).
            wanted = {
                "name": "drafted",
                "connector_type": listed[0]["connector_type"],
                "settings": {"token_ref": "console:token"},
            }
            checked = json.loads(await call("check_source", **wanted))
            assert (checked["exists"], checked["references"]) == (False, ["console:token"])
            drafted = json.loads(await call("add_source", **wanted))["source"]
            assert (drafted["state"], drafted["unconfirmed"]) == ("draft", True)
            edited = json.loads(
                await call(
                    "edit_source",
                    source=drafted["id"],
                    expected_digest=drafted["settings_digest"],
                    settings={"n": 1},
                    schedule="0 * * * *",
                    reconcile_schedule=None,
                )
            )["source"]
            assert (edited["settings"], edited["unconfirmed"]) == ({"n": 1}, True)
            short = {key: edited[key] for key in ("id", "name", "state")}
            for tool, wanted in (("disable_source", short), ("unapprove_source", edited)):
                assert json.loads(await call(tool, source=drafted["id"]))["source"] == wanted
            refused = await mcp.call_tool("sync_source", {"source": drafted["id"]})
            (content,) = refused.content
            assert content.type == "text"
            assert json.loads(content.text)["error"]["code"] == "not_on"
            assert process.send("GET", f"{API}/{drafted['id']}").json()["source"] == edited
        process.stop(signal.SIGTERM)
        assert process.ended()[0] == 0


# --- criterion 3: the files -----------------------------------------------------------------------


def test_each_file_opens_its_own_door_and_the_same_token_opens_one(site: Site, token: str) -> None:
    call = {"name": "list_sources", "arguments": {}}
    with started(site) as process:
        assert ask(process, token, "tools/call", call).status_code == 200
        for method, params in (("tools/list", {}), ("tools/call", call)):
            response = ask(process, site.token, method, params)
            assert (response.status_code, response.json()) == (401, UNAUTHORIZED)
        response = process.send("GET", API, headers={"Authorization": f"Bearer {token}"})
        assert (response.status_code, response.json()) == (401, UNAUTHORIZED)

        site.write_token(site.token, "operator_mcp_token")  # no restart
        for shown in (token, site.token):
            assert ask(process, shown, "tools/list").status_code == 401
        assert process.send("GET", API).status_code == 200
        warned = [each for each in process.records() if each["msg"] == "operator token not usable"]
        assert [(each["file"], each["reason"]) for each in warned] == [
            ("operator_mcp_token", "same_as_operator")
        ]


# --- criterion 5: off by default ------------------------------------------------------------------


def test_the_console_without_the_token_file_is_as_before(site: Site, token: str) -> None:
    (site.secrets / "operator_mcp_token").unlink()
    with started(site) as process:
        assert process.send("GET", "/").status_code == 200
        source = process.add({})
        assert [each["id"] for each in process.send("GET", API).json()["sources"]] == [source["id"]]
        assert ask(process, "x" * 40, "tools/list").status_code == 401
        for shown in (token, site.token):
            assert ask(process, shown, "tools/list").status_code == 401


def imported(site: Site, module: str, port: int, expected: int) -> set[str]:
    """What the process of ``module`` has imported once ``POST /mcp`` at ``port`` has got its
    answer, of the status ``expected``."""
    child = subprocess.Popen(
        [sys.executable, "-X", "importtime", "-m", module],
        cwd=REPO,
        env=site.env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    lines: list[str] = []

    def read() -> None:
        assert child.stderr is not None
        with child.stderr as stream:
            lines.extend(stream)

    def answered() -> list[int]:
        try:
            url = f"http://127.0.0.1:{port}/mcp"
            return [httpx.post(url, json={}, trust_env=False).status_code]
        except httpx.TransportError:
            return []

    reader = threading.Thread(target=read)
    reader.start()
    try:
        assert until(answered) == [expected]
    finally:
        child.kill()
        child.wait(30)
        reader.join(30)
    return {line.rpartition("|")[2].strip() for line in lines if line.startswith("import time:")}


def test_without_a_console_or_without_a_port_there_is_no_endpoint_and_no_sdk(site: Site) -> None:
    """``docs/work/M13-36.md`` criterion 2 too: the token and the identity alone open nothing."""
    site.serve_mcp()
    del site.fields["operator_mcp_http_port"]
    for module in ("brain.operations", "brain.worker.console"):
        without = imported(site, module, site.port, 404)
        assert "brain.operations.app" in without
        assert not [name for name in without if name.split(".")[0] in ("mcp", "mcp_types")]
        assert "brain.operations.mcp_server" not in without
        with pytest.raises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", site.mcp_port), 5)
    site.fields["operator_mcp_http_port"] = site.mcp_port
    found = imported(site, "brain.worker.console", site.mcp_port, 401)
    assert "mcp.server.lowlevel" in found


# --- criterion 9: the end with a call under way ---------------------------------------------------


@pytest.mark.parametrize("mode", MODES, ids=["modern", "legacy"])
def test_a_call_under_way_does_not_keep_the_process(site: Site, token: str, mode: str) -> None:
    """The query waits for a lock that nobody gives back; the process ends in its own time, as with
    a request of the page (``docs/work/M13-7.md`` decision 9)."""
    site.fields["operator_timeout_seconds"] = 120
    call = {"name": "list_sources", "arguments": {}}
    with (
        started(site) as process,
        psycopg.connect(site.url) as other,
        psycopg.connect(site.url, autocommit=True) as seeing,
    ):
        other.execute("LOCK TABLE sources IN ACCESS EXCLUSIVE MODE")

        def waiting() -> bool:
            row = seeing.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                " AND datname = current_database()"
            ).fetchone()
            return row is not None and row[0] == 1

        answer = process.pool.submit(_or_error, process, token, call, mode)
        until(waiting)
        begun = time.monotonic()
        process.stop(signal.SIGTERM)
        code, _ = process.ended()
        assert (code, time.monotonic() - begun < 10) == (0, True), process.shown()
        assert process.last()["msg"] == "console_stopped"
        assert answer.result(20) in (None, 500, 503, 200)
        noted = [each["outcome"] for each in process.records() if each["msg"] == "tool call"]
        assert noted == ["cancelled"]


def _or_error(process: ConsoleProcess, token: str, call: Any, mode: str) -> int | None:
    try:
        return ask(process, token, "tools/call", call, mode).status_code
    except httpx.TransportError:
        return None
