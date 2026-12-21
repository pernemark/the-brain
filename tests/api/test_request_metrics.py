"""Request metrics and composition (M12-10 criteria 10 and 11). Synthetic data only."""

from __future__ import annotations

import logging
import random
import string
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from brain.api import request_metrics
from brain.api.app import create_app
from brain.api.rate_limiter import RateLimiter
from brain.api.request_metrics import (
    BUCKETS,
    METHODS,
    UNMATCHED,
    RequestMetrics,
)
from brain.api.run_identity import RunIdentityConfig
from brain.config import Settings
from tests.api.limit_support import READ, RUN, fields, limited

pytestmark = pytest.mark.anyio

CANARY = "LEAK-CANARY-M12-10-metrics"
WIDE = {"api_rate_limit_per_second": 10_000.0, "api_rate_limit_burst": 100_000}


def app_with(metrics: RequestMetrics | None = None, **values: object) -> FastAPI:
    settings = Settings(secrets_dir=Path("/nonexistent-secrets"), **values)  # type: ignore[arg-type]
    return create_app(settings, {}, metrics=metrics)


async def send(app: FastAPI, method: str, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        return await http.request(method, path)


def label_values(metrics: RequestMetrics) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for _name, labels, _value in metrics.samples():
        for key, value in labels:
            found.setdefault(key, set()).add(value)
    return found


async def test_the_counts_after_a_scripted_sequence() -> None:
    metrics = RequestMetrics()
    app = app_with(metrics)
    script = [
        ("GET", "/healthz"),
        ("GET", "/healthz"),
        ("POST", "/healthz"),
        ("GET", "/nowhere"),
        ("PROPFIND", "/healthz"),
    ]
    statuses = [(await send(app, method, path)).status_code for method, path in script]
    assert statuses == [200, 200, 405, 404, 405]
    requests = {
        labels: value
        for name, labels, value in metrics.samples()
        if name == request_metrics.REQUESTS_TOTAL
    }
    assert requests == {
        (("method", "GET"), ("route", "/healthz"), ("status", "200")): 2.0,
        # A path that matches a route under another method keeps that route's template.
        (("method", "POST"), ("route", "/healthz"), ("status", "405")): 1.0,
        (("method", "GET"), ("route", UNMATCHED), ("status", "404")): 1.0,
        (("method", "OTHER"), ("route", "/healthz"), ("status", "405")): 1.0,
    }
    samples = {(name, labels): value for name, labels, value in metrics.samples()}
    healthz = (("route", "/healthz"),)
    assert samples[(f"{request_metrics.DURATION}_count", healthz)] == 4.0
    assert samples[(f"{request_metrics.DURATION}_bucket", (("le", "+Inf"), *healthz))] == 4.0
    les = [
        dict(labels)["le"]
        for name, labels, _ in metrics.samples()
        if name.endswith("_bucket") and dict(labels)["route"] == "/healthz"
    ]
    assert les == [*map(repr, BUCKETS), "+Inf"]
    assert samples[(request_metrics.RUN_TIMEOUTS_TOTAL, ())] == 0.0
    for name, labels, value in metrics.samples():
        assert type(name) is str
        assert type(value) is float
        assert type(labels) is tuple
        assert all(type(k) is str and type(v) is str for k, v in labels)


async def test_the_histogram_buckets_are_cumulative() -> None:
    metrics = RequestMetrics()
    for seconds in (0.001, 0.02, 0.3, 7.0, 60.0):
        metrics.request("/x", "GET", 200, seconds)
    buckets = [
        value
        for name, labels, value in metrics.samples()
        if name.endswith("_bucket") and dict(labels)["route"] == "/x"
    ]
    assert buckets == [1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 5]
    total = {name: value for name, labels, value in metrics.samples() if name.endswith("_sum")}
    assert total[f"{request_metrics.DURATION}_sum"] == pytest.approx(67.321)


async def test_a_template_is_the_route_and_a_canary_is_in_no_label(db_url: str) -> None:
    harness = limited(db_url)
    app = harness.app
    paths = [f"/{uuid4()}", f"/{CANARY}", f"/_test/{CANARY}", f"/healthz/{CANARY}"]
    for path in paths:
        assert (await send(app, "GET", path)).status_code == 404

    @app.get("/_test/items/{item}")
    async def item(item: str) -> dict[str, str]:
        return {"ok": "yes"}

    assert (await send(app, "GET", f"/_test/items/{CANARY}")).status_code == 200
    assert (await harness.get(RUN)).status_code == 401
    routes = label_values(harness.metrics)["route"]
    assert routes == {UNMATCHED, "/_test/items/{item}", RUN}
    assert CANARY not in repr(harness.metrics.samples())


async def test_the_label_sets_stay_bounded_after_random_paths(
    caplog: pytest.LogCaptureFixture,
) -> None:
    metrics = RequestMetrics()
    app = app_with(metrics, **WIDE)
    rng = random.Random(1210)
    alphabet = string.ascii_letters + string.digits + "-_."
    verbs = ["GET", "POST", "DELETE", "BREW", "PATCH"]
    for _ in range(1000):
        path = "/" + "/".join(
            "".join(rng.choices(alphabet, k=rng.randint(1, 12))) for _ in range(rng.randint(1, 3))
        )
        await send(app, rng.choice(verbs), path)
    values = label_values(metrics)
    assert values["route"] <= {UNMATCHED, "/healthz", "/readyz"}
    assert values["method"] <= METHODS | {"OTHER"}
    assert values["status"] <= {"404", "405"}
    assert len(metrics.samples()) < 60


async def test_the_request_log_names_the_route(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    app = app_with()
    await send(app, "GET", "/healthz")
    await send(app, "GET", f"/{CANARY}")
    logged = [fields(r) for r in caplog.records if r.getMessage() == "request"]
    assert [(f["route"], f["path"], f["status"]) for f in logged] == [
        ("/healthz", "/healthz", 200),
        (UNMATCHED, f"/{CANARY}", 404),
    ]
    assert set(logged[0]) == {"method", "path", "route", "status", "duration_ms"}


async def test_no_route_serves_metrics() -> None:
    metrics = RequestMetrics()
    app = app_with(metrics)
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not [path for path in paths if "metrics" in path]
    response = await send(app, "GET", "/metrics")
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}
    assert "brain_api" not in response.text


async def test_the_recorder_passed_in_is_the_one_that_counts() -> None:
    mine = RequestMetrics()
    app = app_with(mine)
    assert app.state.run_identity.metrics is mine
    await send(app, "GET", "/healthz")
    assert sum(v for n, _, v in mine.samples() if n == request_metrics.REQUESTS_TOTAL) == 1.0
    other = app_with()
    assert type(other.state.run_identity.metrics) is RequestMetrics
    assert other.state.run_identity.metrics is not mine


async def test_create_app_installs_a_limiter_metrics_and_the_timeout() -> None:
    app = app_with(api_run_timeout_seconds=7, api_rate_limit_burst=55, api_rate_limit_clients=500)
    config = app.state.run_identity
    assert type(config) is RunIdentityConfig
    assert type(config.limiter) is RateLimiter
    assert config.limiter.limits.burst == 55
    assert config.limiter.limits.clients == 500
    assert type(config.metrics) is RequestMetrics
    assert config.run_timeout == 7
    defaults = app_with().state.run_identity
    assert type(defaults.limiter) is RateLimiter
    assert defaults.run_timeout == 10.0


async def test_the_test_routes_are_not_part_of_create_app() -> None:
    paths = {getattr(route, "path", "") for route in app_with().routes}
    assert READ not in paths
    assert RUN not in paths
