"""Collectors passed in by a composition root (M12-1 criterion 8, decision 8). Real PostgreSQL."""

from __future__ import annotations

import logging
import secrets

import pytest

from tests.operations.exposition_grammar import parse
from tests.operations.support import UNAVAILABLE_BODY, AConn, Collector, build, operator

pytestmark = pytest.mark.anyio

# The shape of M12-10's ``RequestMetrics.samples()``, written out here (no producer is imported).
VALID = [
    ("brain_api_requests_total", (("method", "GET"), ("route", "/v1/x"), ("status", "200")), 4.0),
    ("brain_api_request_duration_seconds_bucket", (("le", "0.5"), ("route", "/v1/x")), 3.0),
    ("brain_api_request_duration_seconds_bucket", (("le", "+Inf"), ("route", "/v1/x")), 4.0),
    ("brain_api_request_duration_seconds_count", (("route", "/v1/x"),), 4.0),
    ("brain_api_request_duration_seconds_sum", (("route", "/v1/x"),), 0.8),
    ("brain_api_authentications_total", (("outcome", "ok"),), 2.0),
    ("brain_api_run_timeouts_total", (), 0.0),
]
INVALID = [
    ("brain_api_x", (("client", "192.0.2.1"),), 1.0),  # a label outside the allow-list
    ("brain_api_x", (), float("nan")),
    ("api_x", (), 1.0),
    ("brain_jobs", (("kind", "sync"), ("state", "dead")), 9.0),  # an operator family
]


async def test_valid_samples_appear_and_invalid_ones_are_dropped_and_counted(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await operator(aconn)
    collector = Collector([*VALID, *INVALID])
    harness = build(db_url, collectors=[collector])
    with caplog.at_level(logging.INFO):
        response = await harness.get(harness.token())
    assert response.status_code == 200
    families = parse(response.text)
    assert families["brain_api_request_duration_seconds"].type == "histogram"
    assert families["brain_api_requests_total"].type == "counter"
    assert len(families["brain_api_request_duration_seconds"].samples) == 4
    assert "brain_api_x" not in families
    assert "api_x" not in response.text
    assert 'brain_jobs{kind="sync",state="dead"}' not in response.text
    [record] = [r for r in caplog.records if r.getMessage() == "metric samples dropped"]
    assert getattr(record, "fields", None) == {"dropped": len(INVALID)}


async def test_a_raising_collector_is_503_with_no_partial_body_and_no_text_logged(
    db_url: str, aconn: AConn, caplog: pytest.LogCaptureFixture
) -> None:
    await operator(aconn)
    mark = f"LEAK-CANARY-{secrets.token_hex(8)}"
    good = Collector(VALID)
    bad = Collector(error=RuntimeError(mark))
    harness = build(db_url, collectors=[good, bad])
    with caplog.at_level(logging.DEBUG):
        response = await harness.get(harness.token())
    assert (response.status_code, response.content) == (503, UNAVAILABLE_BODY)
    assert bad.calls == 1
    logged = caplog.text + "".join(repr(r.__dict__) for r in caplog.records)
    assert "RuntimeError" in logged  # the class name only
    assert mark not in logged


async def test_collectors_are_never_called_for_a_refused_request(db_url: str, aconn: AConn) -> None:
    await operator(aconn)
    await operator(aconn, "disabled-ops", enabled=False)
    collector = Collector(VALID)
    harness = build(
        db_url, collectors=[collector], operator_identities=["ops-monitor", "disabled-ops"]
    )
    refused = [
        await harness.get(),
        await harness.get("unknown-token"),
        await harness.get(harness.token("user", "alice")),
        await harness.get(harness.token("service", "unlisted")),
        await harness.get(harness.token("service", "disabled-ops")),
    ]
    assert [r.status_code for r in refused] == [401, 401, 403, 403, 403]
    assert collector.calls == 0
    assert (await harness.get(harness.token())).status_code == 200
    assert collector.calls == 1
