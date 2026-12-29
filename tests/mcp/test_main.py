"""The process (M10-7 decision 1). Synthetic data only."""

from __future__ import annotations

import hashlib
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from brain.api.__main__ import server_options
from brain.config import Settings
from brain.mcp import __main__ as entry
from tests.api.run_support import UNAUTHORIZED_BODY
from tests.mcp.support import message, protocol_headers


def test_it_is_served_as_the_api_is(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: captured.update(options))
    monkeypatch.setattr(entry, "configure", lambda settings: None)
    monkeypatch.setenv("BRAIN_HTTP_HOST", "127.0.0.1")
    monkeypatch.setenv("BRAIN_HTTP_PORT", "8123")
    entry.main()
    assert captured == {**server_options(Settings()), "ws": "none"}
    assert captured["backlog"] == 64
    assert captured["port"] == 8123
    # the peer's address is what the rate limit counts by: no second reading of the proxy's header
    assert captured["proxy_headers"] is False


def test_the_process_lists_its_tools_and_refuses_every_run(tmp_path: Path) -> None:
    """Without a file ``caller_tokens`` no token is good. It needs no database to start, writes
    nothing to disk and nothing of a request to its log."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    environment = {
        **{name: value for name, value in os.environ.items() if not name.startswith("BRAIN_")},
        "BRAIN_HTTP_HOST": "127.0.0.1",
        "BRAIN_HTTP_PORT": str(port),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "brain.mcp"],
        cwd=tmp_path,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    own = [("Authorization", "Bearer LEAKCANARYM107")]
    call = message("tools/call", {"name": "search", "arguments": {"query": "LEAKCANARYM107"}})
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as http:
            deadline = time.monotonic() + 30
            while True:
                try:
                    health = http.get("/healthz")
                    break
                except httpx.TransportError:
                    assert process.poll() is None, "the server ended early"
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
            headers = [*protocol_headers("tools/list"), *own]
            listed = http.post("/mcp", json=message("tools/list"), headers=headers)
            headers = [*protocol_headers("tools/call", "search"), *own]
            refused = http.post("/mcp", json=call, headers=headers)
    finally:
        process.terminate()
        output, _ = process.communicate(timeout=10)
    assert (health.status_code, health.json()) == (200, {"status": "ok"})
    assert len(listed.json()["result"]["tools"]) == 3
    assert (refused.status_code, refused.content) == (401, UNAUTHORIZED_BODY)
    assert list(tmp_path.iterdir()) == []
    assert '"path": "/search"' in output
    assert "LEAKCANARYM107" not in output


@pytest.mark.parametrize("module", ["brain.api", "brain.mcp"])
def test_the_process_checks_the_callers_tokens(tmp_path: Path, module: str) -> None:
    """A token that the file lists gets past the authentication (and fails for want of a database);
    one that it does not list is refused."""
    token = secrets.token_hex(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    (tmp_path / "caller_tokens").write_text(f"{digest} someone\n")
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    environment = {
        **{name: value for name, value in os.environ.items() if not name.startswith("BRAIN_")},
        "BRAIN_HTTP_HOST": "127.0.0.1",
        "BRAIN_HTTP_PORT": str(port),
        "BRAIN_SECRETS_DIR": str(tmp_path),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    process = subprocess.Popen(
        [sys.executable, "-m", module],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    call = message("tools/call", {"name": "search", "arguments": {"query": "x"}})
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=30) as http:
            deadline = time.monotonic() + 30
            while True:
                try:
                    http.get("/healthz")
                    break
                except httpx.TransportError:
                    assert process.poll() is None, "the server ended early"
                    assert time.monotonic() < deadline
                    time.sleep(0.1)
            answers = []
            for presented in (token, token[::-1] + "x"):
                own = [("Authorization", f"Bearer {presented}")]
                if module == "brain.mcp":
                    headers = [*protocol_headers("tools/call", "search"), *own]
                    answers.append(http.post("/mcp", json=call, headers=headers))
                else:
                    answers.append(http.get("/search", params={"query": "x"}, headers=own))
    finally:
        process.terminate()
        process.wait(timeout=10)
    listed, unlisted = answers
    assert listed.status_code == (200 if module == "brain.mcp" else 503)
    assert "unavailable" in listed.text
    assert (unlisted.status_code, unlisted.content) == (401, UNAUTHORIZED_BODY)
