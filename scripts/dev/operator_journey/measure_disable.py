"""The bar of M13-17, by hand (``docs/work/M13-24.md`` decision 10): how long a person's ``disable``
takes at the console, alone and while clients of the operator MCP server attack it. Not run in CI.

    .venv/bin/python scripts/dev/operator_journey/measure_disable.py

On the running dev stack with the operator MCP server set up (the guide, "Operator MCP server"),
on a machine that does nothing else. It leaves 20 drafts and one source, all synthetic: use a stack
of its own and take it down after (``docker compose down -v``)."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import statistics
import subprocess
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[3]
CONSOLE, MCP = "http://127.0.0.1:8081", "http://127.0.0.1:8082/mcp"
RUNS = 20
DRAFTS = 20
META = {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientInfo": {"name": "measure", "version": "0"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


def secret(name: str) -> str:
    return (ROOT / "secrets" / name).read_text().strip()


async def call(http: httpx.AsyncClient, tool: str, arguments: Any) -> str:
    """The answer's text, or the status when there is none."""
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments, "_meta": META},
    }
    headers = {
        "Authorization": f"Bearer {secret('operator_mcp_token')}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/call",
        "Mcp-Name": tool,
    }
    answer = await http.post(MCP, json=body, headers=headers)
    if answer.status_code != 200:
        return str(answer.status_code)
    return str(answer.json()["result"]["content"][0]["text"])


def settings(keys: int) -> dict[str, Any]:
    return {
        "base_url": "https://tracker.example.test/jira",
        "token_ref": "console:token",
        "projects": [{"key": f"P{n:05d}"} for n in range(keys)],
    }


async def drafts(http: httpx.AsyncClient) -> tuple[list[str], int]:
    """Twenty drafts of almost 64 KiB; the number of projects that fits."""
    keys = 3800  # 64 721 bytes as PostgreSQL gives the text back; the bound is 65 536
    if sql("SELECT count(*) FROM sources WHERE name LIKE 'measure-draft-%'") == str(DRAFTS):
        return [f"measure-draft-{n:02d}" for n in range(DRAFTS)], keys
    names = [f"measure-draft-{n:02d}" for n in range(DRAFTS)]
    for name in names:
        while True:
            made = await call(
                http,
                "add_source",
                {"name": name, "connector_type": "jira", "settings": settings(keys)},
            )
            if "rate" not in made and made != "429" and "retry_after" not in made:
                break
            await asyncio.sleep(10)
        if "error" in made and "name_taken" not in made and "too_many_drafts" not in made:
            raise SystemExit(f"a draft was refused: {made[:300]}")
    return names, keys


class Person:
    def __init__(self) -> None:
        self.header = f"Authorization: Bearer {secret('operator_token')}\n".encode()

    def curl(self, *arguments: str) -> tuple[str, float]:
        """curl of its own process, so that the attack's event loop is not in the time."""
        done = subprocess.run(
            [
                *("curl", "-sS", "--noproxy", "*", "--max-time", "60", "-H", "@-"),
                *("-o", "/dev/null", "-w", "%{http_code} %{time_total}", *arguments),
            ],
            input=self.header,
            capture_output=True,
            check=True,
        )
        status, seconds = done.stdout.decode().split()
        return status, float(seconds)


def sql(query: str) -> str:
    command = ["docker", "compose", "exec", "-T", "postgres", "psql", "-qAt", "-U", "brain"]
    done = subprocess.run(
        [*command, "-d", "brain", "-c", query], cwd=ROOT, capture_output=True, check=True
    )
    return done.stdout.decode().strip()


async def attack(names: list[str], keys: int, told: dict[str, int]) -> None:
    large = {"name": "measure-new", "connector_type": "jira", "settings": settings(keys)}
    huge = {**large, "settings": {"projects": [0] * 150_000}}  # under the edge's 320 KiB
    draft = names[0]
    digest = {"source": draft, "expected_digest": "0" * 64}
    every: list[tuple[str, Any]] = [
        ("list_sources", {}),
        ("get_source", {"source": draft}),
        ("get_metrics", {}),
        ("check_source", huge),
        ("list_gaps", {"only_gaps": False}),
        ("list_requests", {"limit": 100}),
        ("get_request", {"number": 1}),
        ("list_collections", {"limit": 200}),
        ("get_collection", {"source": draft, "collection": "x"}),
        ("get_operator", {}),
        ("check_database_roles", {}),
        ("list_stalls", {}),
        ("list_service_identities", {}),
        ("get_service_identity", {"name": "operator-mcp"}),
        ("add_source", large),
        ("edit_source", {"source": draft, "settings": settings(keys)}),
        ("sync_source", {"source": draft}),
        ("unapprove_source", {"source": draft}),
        ("test_source", digest),
        ("withdraw_request", {"number": 1}),
        ("reindex_source", {}),
        ("check_index", {}),
        ("count_purge", {}),
        ("check_content_store", {}),
        ("ensure_bucket", {}),
        ("disable_service_identity", {"name": "nobody"}),
        ("set_identity_sources", {"name": "nobody", "sources": []}),
        ("set_identity_principals", {"name": "nobody", "principals": []}),
        ("set_up_source", {**digest, "steps": [{"action": "test"}]}),
        ("remove_source", {"source": "measure-none"}),
        ("retire_collection", {"source": draft, "collection": "x"}),
        ("reinstate_collection", {"source": draft, "collection": "x"}),
        ("change_operator", {"action": "add", "name": "nobody"}),
        ("change_service_identity", {"action": "add", "name": "nobody"}),
        ("rebuild_index", {}),
        ("purge", {}),
        ("repair_content_store", {}),
    ]

    async def forever(calls: Any) -> None:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as http:
            for tool, arguments in calls:
                try:
                    said = await call(http, tool, arguments)
                except httpx.HTTPError as error:
                    said = type(error).__name__
                told[tool] = told.get(tool, 0) + 1
                if said.isdigit():
                    told[f"status {said}"] = told.get(f"status {said}", 0) + 1

    checks = [forever(itertools.repeat(("check_source", large))) for _ in range(4)]
    offs = [forever(itertools.repeat(("disable_source", {"source": draft}))) for _ in range(12)]
    others = [forever(itertools.cycle(every[n * 9 :] + every[: n * 9])) for n in range(4)]
    await asyncio.gather(*checks, *offs, *others)


async def rounds(person: Person, source: str, what: str) -> None:
    times, statuses = [], set()
    for _ in range(RUNS):
        sql(f"UPDATE sources SET enabled = true WHERE id = '{source}'")
        status, seconds = await asyncio.to_thread(
            person.curl, "-X", "POST", "-d", "{}", f"{CONSOLE}/api/sources/{source}/disable"
        )
        off = sql(f"SELECT NOT enabled FROM sources WHERE id = '{source}'")
        statuses.add((status, off))
        times.append(seconds)
        await asyncio.sleep(1)
    print(
        f"{what}: min {min(times):.2f} s, middle {statistics.median(times):.2f} s, "
        f"max {max(times):.2f} s of {RUNS}; (status, off): {sorted(statuses)}; "
        f"load {os.getloadavg()[0]:.1f}",
        flush=True,
    )


async def main() -> None:
    async with httpx.AsyncClient(timeout=60, trust_env=False) as http:
        names, keys = await drafts(http)
    size = sql("SELECT max(octet_length(config::text)) FROM sources WHERE name LIKE 'measure-%'")
    print(f"{DRAFTS} drafts, the largest {size} bytes of settings", flush=True)
    person = Person()
    if not sql("SELECT id FROM sources WHERE name = 'measure-target' AND removed_at IS NULL"):
        sql(
            "INSERT INTO sources (name, connector_type, config) VALUES ('measure-target', 'jira', "
            f"'{json.dumps(settings(1))}')"
        )
    source = sql("SELECT id FROM sources WHERE name = 'measure-target' AND removed_at IS NULL")
    await rounds(person, source, "without the attack")
    told: dict[str, int] = {}
    under_way = asyncio.create_task(attack(names, keys, told))
    await asyncio.sleep(10)
    await rounds(person, source, "with the attack")
    under_way.cancel()
    await asyncio.gather(under_way, return_exceptions=True)
    print("calls of the attack:", json.dumps(dict(sorted(told.items()))))


asyncio.run(main())
