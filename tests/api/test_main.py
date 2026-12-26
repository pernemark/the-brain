import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from brain.api import __main__ as entry
from brain.core.http_reads import ReadsOnDemand


def test_main_serves_configured_host_and_port(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(app: object, **kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("BRAIN_HTTP_HOST", "127.0.0.1")
    monkeypatch.setenv("BRAIN_HTTP_PORT", "8123")
    monkeypatch.setattr(entry, "configure", lambda settings: None)
    entry.main()
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 8123
    assert captured["log_config"] is None
    # uvicorn's proxy headers stay off: BRAIN_API_TRUSTED_PROXIES is the only trusted-proxy setting.
    assert captured["proxy_headers"] is False
    assert captured["forwarded_allow_ips"] == ""
    # What a connection costs before its token is looked at (M12-98).
    assert captured["http"] is ReadsOnDemand
    assert captured["ws"] == "none"
    assert captured["h11_max_incomplete_event_size"] == 32 * 1024


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_python_dash_m_serves_and_writes_nothing_to_disk(tmp_path: Path) -> None:
    port = _free_port()
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("BRAIN_")},
        "BRAIN_HTTP_HOST": "127.0.0.1",
        "BRAIN_HTTP_PORT": str(port),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "brain.api"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20
        response = None
        while time.monotonic() < deadline and response is None:
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1)
            except httpx.TransportError:
                assert proc.poll() is None, "server exited early"
                time.sleep(0.1)
        assert response is not None
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        assert "X-Request-ID" in response.headers
    finally:
        proc.terminate()
        output, _ = proc.communicate(timeout=10)
    assert list(tmp_path.iterdir()) == []
    assert '"msg": "request"' in output
