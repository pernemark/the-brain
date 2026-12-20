import json
import logging
from collections.abc import Iterator

import httpx
import pytest

from brain.api.app import create_app
from brain.config import Settings
from brain.core.health import Check
from brain.core.log import configure

pytestmark = pytest.mark.anyio


async def _ok() -> bool:
    return True


async def _false() -> bool:
    return False


async def _boom() -> bool:
    raise RuntimeError("secret-sentinel-text")


def _client(checks: dict[str, Check] | None = None) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(
        app=create_app(Settings(), {} if checks is None else checks), raise_app_exceptions=False
    )
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
def json_logs() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    configure(Settings())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    yield
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    root.handlers[:] = handlers
    root.setLevel(level)


async def test_healthz_ok_without_touching_checks() -> None:
    async def must_not_run() -> bool:
        raise AssertionError("healthz ran a readiness check")

    async with _client({"dep": must_not_run}) as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_with_no_checks_is_ok() -> None:
    async with _client() as client:
        response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {}}


async def test_readyz_passing_check() -> None:
    async with _client({"dep": _ok}) as client:
        response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"dep": "ok"}}


async def test_readyz_failing_check_is_503() -> None:
    async with _client({"good": _ok, "bad": _false}) as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "failed", "checks": {"good": "ok", "bad": "failed"}}


async def test_readyz_raising_check_is_503_without_exception_text() -> None:
    async with _client({"bad": _boom}) as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "failed", "checks": {"bad": "failed"}}
    assert "secret-sentinel-text" not in response.text
    assert "RuntimeError" not in response.text


async def test_generated_request_id_is_echoed() -> None:
    async with _client() as client:
        first = await client.get("/healthz")
        second = await client.get("/healthz")
    assert first.headers["X-Request-ID"] != second.headers["X-Request-ID"]
    assert len(first.headers["X-Request-ID"]) <= 64


@pytest.mark.parametrize("value", ["abc-123", "A" * 64, "0"])
async def test_valid_caller_request_id_is_kept(value: str) -> None:
    async with _client() as client:
        response = await client.get("/healthz", headers={"X-Request-ID": value})
    assert response.headers["X-Request-ID"] == value


@pytest.mark.parametrize(
    "value", ["A" * 65, "has space", "a_b", "a.b", "a/b", "<script>", b"caf\xe9", "a\tb", ""]
)
async def test_invalid_caller_request_id_is_replaced(value: str | bytes) -> None:
    async with _client() as client:
        raw = value.encode("latin-1") if isinstance(value, str) else value
        response = await client.get("/healthz", headers=[(b"X-Request-ID", raw)])
    echoed = response.headers["X-Request-ID"]
    assert echoed != (value.decode("latin-1") if isinstance(value, bytes) else value)
    assert 0 < len(echoed) <= 64
    assert all(c.isalnum() or c == "-" for c in echoed)


async def test_log_injection_attempt_is_neutralised(
    json_logs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    del json_logs
    evil = "x\r\n" + json.dumps({"msg": "forged"})
    async with _client() as client:
        response = await client.get("/healthz", headers={"X-Request-ID": evil})
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert len(lines) == 1
    assert "forged" not in out
    assert json.loads(lines[0])["request_id"] == response.headers["X-Request-ID"] != evil


async def test_request_id_is_in_log_line(
    json_logs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    del json_logs
    async with _client() as client:
        await client.get("/healthz", headers={"X-Request-ID": "rid-42"})
    (entry,) = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert entry["request_id"] == "rid-42"
    assert entry["path"] == "/healthz"
    assert entry["status"] == 200
    assert entry["method"] == "GET"
    assert entry["logger"] == "brain.api"


async def test_unhandled_error_returns_generic_500_with_request_id(
    json_logs: None, capsys: pytest.CaptureFixture[str]
) -> None:
    del json_logs
    app = create_app(Settings())

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret-sentinel-text")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom", headers={"X-Request-ID": "rid-9"})
    assert response.status_code == 500
    assert response.json() == {"status": "error"}
    assert response.headers["X-Request-ID"] == "rid-9"
    assert "secret-sentinel-text" not in response.text
    assert "secret-sentinel-text" not in capsys.readouterr().out


async def test_readyz_leaks_no_exception_text_to_the_body_or_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def leaky() -> bool:
        raise RuntimeError("postgresql://brain:sentinel-readyz-password@db.internal/brain")

    caplog.set_level(logging.DEBUG)
    async with _client({"database": leaky}) as client:
        response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "failed", "checks": {"database": "failed"}}
    everything = response.text + caplog.text + " ".join(str(vars(r)) for r in caplog.records)
    assert "sentinel-readyz-password" not in everything
    assert "db.internal" not in everything
