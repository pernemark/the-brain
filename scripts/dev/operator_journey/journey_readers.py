"""The callers of the journey and what reaches them (``docs/work/M13-24.md`` decision 7 and
criterion 6): two reading identities, made with the operator's command, and every answer the
readers' MCP server and the read API give them."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from console_stack import ROOT, Stack, need
from journey_mcp import OPERATOR, READERS, Mcp

from brain.connectors.jira.instance import instance_key
from brain.connectors.jira.principal_policy import group_principal

API = "http://127.0.0.1:8000"
CALLERS = ROOT / "secrets/caller_tokens"
IN, OUT, OFF = ("synthetic-journey-in", "synthetic-journey-out", "synthetic-journey-off")
UNKNOWN = "00000000-0000-4000-8000-000000000000"
# What differs between two answers by their time or by the run alone.
VARIES = re.compile(r'"(?:now|at|request_id|as_of|generated_at)":\s*"[^"]*"')


# The operator's command for reading identities, several times in one container: ``$digest``
# stands for the digest that the last ``show`` printed.
_MANY = """
import contextlib, io, json, re, sys
from brain.operations.service_identity import main

done, digest = [], ""
for arguments in json.load(sys.stdin):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main([digest if each == "$digest" else each for each in arguments])
    done.append([code, out.getvalue()])
    for found in re.findall("digest: ([0-9a-f]{64})", out.getvalue()):
        digest = found
print(json.dumps(done))
"""


def commands(stack: Stack, *each: list[str]) -> list[int]:
    """The exit code of each command, run in the stack in this order."""
    run = ("docker", "compose", "run", "--rm", "--no-deps", "-T", "operator-identity")
    done = subprocess.run(
        [*run, "python", "-c", _MANY],
        cwd=ROOT,
        env={**os.environ, **stack._env()},
        input=json.dumps(each).encode(),
        capture_output=True,
        timeout=180,
        check=False,
    )
    need(done.returncode == 0, "the command for reading identities did not run")
    return [code for code, _ in json.loads(done.stdout.decode().splitlines()[-1])]


def _made(name: str) -> list[list[str]]:
    """Added, and off. The first is refused when the identity is there."""
    return [["add", name], ["disable", name]]


def _set(
    name: str, sources: list[str], principals: list[str], *, enable: bool = True
) -> list[list[str]]:
    given_sources = [part for each in sources for part in ("--source", each)]
    given = [part for each in principals for part in ("--principal", each)]
    switched = [["show", name], ["enable", name, "--expected", "$digest"]] if enable else []
    return [["set-sources", name, *given_sources], ["set-principals", name, *given], *switched]


class Readers:
    def __init__(self, stack: Stack, base_url: str, group: str) -> None:
        self.stack = stack
        instance = instance_key(base_url)
        self.group = str(group_principal(instance, group))
        self.others = str(group_principal(instance, "synthetic-others"))
        self.tokens: dict[str, Path] = {}
        self.api_answers: list[str] = []
        self.crossed_answers: list[bytes] = []
        self.mcp: dict[str, Mcp] = {}

    def make(self) -> None:
        """``in`` and ``out`` are switched on and have a token; ``off`` has one and is off."""
        codes = commands(
            self.stack,
            *[step for name in (IN, OUT, OFF) for step in _made(name)],
            *_set(IN, [], [self.group]),
            *_set(OUT, [], [self.others]),
            *_set(OFF, [], [self.others], enable=False),
        )
        need(not any(codes[6:]), f"the identities are not set up: {codes}")
        lines = []
        for name in (IN, OUT, OFF):
            token = secrets.token_hex(32)
            path = self.stack.work / f"{name}.token"
            path.write_text(token)
            self.tokens[name] = path
            lines.append(f"{hashlib.sha256(token.encode()).hexdigest()} {name}\n")
            self.mcp[name] = Mcp(READERS, path)
        with CALLERS.open("a") as file:
            file.writelines(lines)

    def named(self, *names: str) -> None:
        """Identities that hold nothing and have no token."""
        codes = commands(self.stack, *[step for name in names for step in _made(name)])
        need(not any(codes[1::2]), f"not switched off: {codes}")

    def see(self, source: str) -> None:
        """``in`` and ``out`` come to read the source, with the group and without it."""
        codes = commands(
            self.stack, *_set(IN, [source], [self.group]), *_set(OUT, [source], [self.others])
        )
        need(not any(codes), f"the identities do not come to read it: {codes}")

    def get(self, name: str, path: str, token: str | None = None) -> tuple[int, str]:
        """The read API, by ``name``'s token unless another is given."""
        given = token if token is not None else self.tokens[name].read_text()
        request = urllib.request.Request(API + path, headers={"Authorization": f"Bearer {given}"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=30) as answer:
                status, body = answer.status, answer.read().decode()
        except urllib.error.HTTPError as refused:
            status, body = refused.code, refused.read().decode()
        self.api_answers.append(body)
        return status, body

    def everything(self, name: str, word: str, asset: str = UNKNOWN) -> list[str]:
        """The list of tools, each reading and each refusal, without what varies."""
        client = self.mcp[name]
        found = [client.tools()]
        for tool, arguments in (
            ("search", {"query": word}),
            ("search", {"query": ""}),
            ("read", {"asset": asset}),
            ("related", {"asset": asset}),
            ("read", {"asset": "no-id"}),
        ):
            found.append(repr(client.call(tool, arguments)))
        for path in (
            f"/search?query={word}",
            "/search?query=",
            f"/read/{asset}",
            f"/related/{asset}",
            "/read/no-id",
        ):
            found.append(repr(self.get(name, path)))
        return [VARIES.sub('"-"', each).replace(asset, "<asset>") for each in found]

    def found(self, name: str, word: str) -> list[dict[str, Any]]:
        status, body = self.get(name, f"/search?query={word}")
        need(status == 200, f"search of {name} answers {status}")
        refused, text = self.mcp[name].call("search", {"query": word})
        need(not refused, f"search over MCP of {name} is refused")
        api, mcp = json.loads(body)["results"], json.loads(text)["results"]
        ids = [each["asset"] for each in api]
        need(ids == [each["asset"] for each in mcp], "the two ways find something else")
        results: list[dict[str, Any]] = api
        return results

    def crossed(self) -> int:
        """Each token at each port: only the right one opens, and a refusal says nothing of whose
        token it is. A disabled identity is refused."""
        operator = (ROOT / "secrets/operator_token").read_text().strip()
        console = (ROOT / "secrets/operator_mcp_token").read_text().strip()
        tokens = {"operator": operator, "operator MCP": console, "nobody's": "0" * 64}
        tokens["caller"] = self.tokens[IN].read_text()
        tokens["disabled caller"] = self.tokens[OFF].read_text()
        ports = {
            8081: ("operator", "http://127.0.0.1:8081/api/sources", None),
            8082: ("operator MCP", OPERATOR, _call("list_sources", {})),
            8000: ("caller", f"{API}/search?query=synthetic", None),
            8001: ("caller", READERS, _call("search", {"query": "synthetic"})),
        }
        asked = 0
        for port, (right, url, body) in ports.items():
            said: dict[str, tuple[int, bytes]] = {}
            for whose, token in tokens.items():
                said[whose] = _send(url, token, body)
                self.crossed_answers.append(said[whose][1])
                asked += 1
                status = said[whose][0]
                if whose == right:
                    need(status == 200, f"the right token at {port} answers {status}")
                else:
                    need(status in (401, 403), f"the {whose} token at {port} answers {status}")
            for whose in ("operator", "operator MCP", "caller"):
                if whose != right:
                    same = _plain(said[whose]) == _plain(said["nobody's"])
                    need(same, f"at {port} the {whose} token is told from nobody's")
        need(_send(f"{API}/search?query=a", tokens["disabled caller"], None)[0] == 403, "disabled")
        return asked


def _call(tool: str, arguments: dict[str, str]) -> bytes:
    """One tool call as a client sends it. (The readers' server lists its tools to anybody.)"""
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "journey", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    params = {"name": tool, "arguments": arguments, "_meta": meta}
    return json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
    ).encode()


def _plain(answer: tuple[int, bytes]) -> tuple[int, str]:
    return answer[0], VARIES.sub('"-"', answer[1].decode())


def _send(url: str, token: str, body: bytes | None) -> tuple[int, bytes]:
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        headers |= {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2026-07-28",
            "Mcp-Method": "tools/call",
            "Mcp-Name": json.loads(body)["params"]["name"],
        }
    request = urllib.request.Request(url, data=body, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=30) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as refused:
        return refused.code, refused.read()
