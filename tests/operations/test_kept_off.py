"""The operator app is kept off the caller-facing app (M12-1 criterion 7, decision 1)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import uvicorn
from fastapi.routing import APIRoute

from brain.api.app import create_app
from brain.core.http_reads import ReadsOnDemand
from brain.operations import __main__ as entry
from brain.operations.app import create_operator_app
from tests.operations.support import fetch, settings

SRC = Path(__file__).resolve().parents[2] / "src" / "brain"


def paths(app: object) -> set[str]:
    return {getattr(route, "path", "") for route in getattr(app, "routes", [])}


def test_the_caller_facing_app_has_no_metrics_or_operator_route() -> None:
    app = create_app(settings(), checks={})  # the route table only: the app is not started
    found = paths(app)
    assert "/healthz" in found  # the control
    assert not [p for p in found if "metrics" in p.lower() or "operator" in p.lower()]


def test_the_operator_app_has_exactly_two_routes_and_no_docs() -> None:
    app = create_operator_app(settings())
    assert paths(app) == {"/metrics", "/healthz"}
    assert {r.path: r.methods for r in app.routes if isinstance(r, APIRoute)} == {
        "/metrics": {"GET"},
        "/healthz": {"GET"},
    }
    assert (app.docs_url, app.redoc_url, app.openapi_url) == (None, None, None)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/readyz", "/metrics/"])
async def test_no_other_path_answers(path: str) -> None:
    response = await fetch(create_operator_app(settings()), path, [])
    assert response.status_code in (404, 307)
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_healthz_needs_no_credentials_and_reads_nothing() -> None:
    response = await fetch(create_operator_app(settings()), "/healthz", [])
    assert (response.status_code, response.json()) == (200, {"status": "ok"})
    assert response.headers["cache-control"] == "no-store"


def imported(package: str) -> set[str]:
    names: set[str] = set()
    for path in (SRC / package).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module)
    return names


def test_operations_and_api_never_import_each_other() -> None:
    assert not [n for n in imported("operations") if n == "brain.api" or n.startswith("brain.api.")]
    found = imported("api")
    assert not [n for n in found if n == "brain.operations" or n.startswith("brain.operations.")]
    assert "brain.config" in imported("operations")  # the control


def test_main_serves_the_operator_host_and_port(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(app: object, **kwargs: object) -> None:
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setenv("BRAIN_OPERATOR_HTTP_HOST", "127.0.0.2")
    monkeypatch.setenv("BRAIN_OPERATOR_HTTP_PORT", "9123")
    monkeypatch.setattr(entry, "configure", lambda settings: None)
    entry.main()
    assert captured["host"] == "127.0.0.2"
    assert captured["port"] == 9123
    assert captured["log_config"] is None
    assert captured["access_log"] is False
    assert captured["proxy_headers"] is False
    assert captured["http"] is ReadsOnDemand  # what a connection costs before the token (M12-98)
    assert captured["ws"] == "none"
    assert captured["h11_max_incomplete_event_size"] == 32 * 1024
    assert paths(captured["app"]) == {"/metrics", "/healthz"}
