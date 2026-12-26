"""The pure parts of the tools for requests (``docs/work/M13-29.md`` decisions 1 and 6): how a call
becomes a request, what is refused before that, and what the texts and one line say."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.core.operator_requests import RequestLine
from brain.operations import mcp_request_texts, mcp_texts
from brain.operations.mcp_answer_calc import Refused, number_of
from brain.operations.mcp_args_policy import app_call
from brain.operations.request_answer_calc import request_answer
from brain.operations.request_body_policy import MAX_NUMBER, STATES

ID = "00000000-0000-4000-8000-00000000000a"
TEST = {"source": ID, "expected_digest": "d"}
ON_ONE = ("get_request", "withdraw_request")


def refusal(name: str, arguments: Any) -> str:
    with pytest.raises(Refused) as told:
        app_call(name, arguments)
    assert told.value.__cause__ is None
    assert told.value.__context__ is None
    return told.value.detail


def test_each_tool_is_one_request() -> None:
    made = app_call("test_source", TEST)
    assert (made.method, made.path, made.source, made.number) == (
        *("POST", "/api/requests"),
        *(ID, None),
    )
    assert json.loads(made.body) == {**TEST, "steps": [{"action": "test"}]}
    bounds = {"sample": 20, "timeout_seconds": 900}
    (step,) = json.loads(app_call("test_source", {**TEST, **bounds}).body)["steps"]
    assert step == {"action": "test", **bounds}
    for name, method, path, body in (
        ("get_request", "GET", "", b""),
        ("withdraw_request", "POST", "/withdraw", b"{}"),
    ):
        made = app_call(name, {"number": MAX_NUMBER})
        assert (made.method, made.path, made.body, made.source, made.number) == (
            *(method, f"/api/requests/{MAX_NUMBER}{path}", body),
            *("", MAX_NUMBER),
        )
    made = app_call("list_requests", {"state": "lost", "before": 7, "limit": 100})
    assert (made.method, made.path, made.query) == (
        *("GET", "/api/requests"),
        (("state", "lost"), ("before", "7"), ("limit", "100")),
    )
    assert app_call("list_requests", None).query == ()


def test_the_arguments_that_are_refused_here() -> None:
    for key in TEST:
        assert refusal("test_source", {k: v for k, v in TEST.items() if k != key}) == (
            f"invalid {key}"
        )
    for source in (ID.upper(), f"{ID}/x", f"{ID}\n", "", "..", "wiki"):
        assert refusal("test_source", {**TEST, "source": source}) == "invalid source"
    for key, value in (
        *(("source", None), ("source", 1), ("expected_digest", None), ("expected_digest", 1)),
        *(("sample", 0), ("sample", 21), ("sample", 5.0), ("sample", True), ("sample", None)),
        *(("timeout_seconds", 0), ("timeout_seconds", 901), ("timeout_seconds", "120")),
    ):
        assert refusal("test_source", {**TEST, key: value}) == f"invalid {key}"
    for extra in ("steps", "channel", "asked_by", "needs_person", "action", "unconfirmed"):
        assert refusal("test_source", {**TEST, extra: "canary"}) == "invalid"
    for name in ON_ONE:
        assert refusal(name, {}) == "invalid number"
        assert refusal(name, {"number": 1, "source": ID}) == "invalid"
        for number in (0, -1, MAX_NUMBER + 1, 1.0, "1", True, None, 10**5000):
            assert refusal(name, {"number": number}) == "invalid number"
    for key, value in (
        *(("state", "nope"), ("state", None), ("before", 0), ("before", MAX_NUMBER + 1)),
        *(("limit", 0), ("limit", 101), ("limit", "5")),
    ):
        assert refusal("list_requests", {key: value}) == f"invalid {key}"


def test_the_texts_say_what_a_client_must_know() -> None:
    told = {tool.name: tool.description or "" for tool in mcp_request_texts.TOOLS}
    for word in ("never a result", "get_request", "get_source", "unconfirmed", "gave_way", "30"):
        assert word in told["test_source"], word
    assert all(f"`{state}`" in told["list_requests"] for state in STATES)
    assert "timeout_seconds" in told["get_request"]
    for word in ("test_source", "get_request"):
        assert word in mcp_texts.INSTRUCTIONS


NOW = datetime(2026, 1, 2, tzinfo=UTC)


def line(state: str, decided_at: datetime | None) -> RequestLine:
    values: dict[str, Any] = {
        **{"number": 12, "state": state, "channel": "mcp", "asked_by": "operator-mcp"},
        **{"asked_at": NOW, "expires_at": NOW + timedelta(hours=24), "source_id": None},
        **{"settings_digest": None, "needs_person": True, "performer": "console"},
        **{"decided_by": None, "decided_at": decided_at, "started_at": None},
        **{"lease_until": NOW, "finished_at": None, "failed_code": None, "actions": ["enable"]},
    }
    return RequestLine(**values)


def test_until_when_a_request_is_good() -> None:
    """Only one that still can be carried out has a time at which it cannot any more."""
    for state in STATES:
        for decided, queued in (
            (None, "00"),
            (NOW + timedelta(hours=6), "06"),
        ):
            answer = request_answer(line(state, decided), None, NOW)
            wanted = {"waiting": "00", "queued": queued}.get(state)
            shown = answer["request"]["expires_at"]
            assert (shown and shown[:13]) == (wanted and f"2026-01-03T{wanted}"), state
    assert number_of(json.dumps(answer)) == 12


def test_no_repr_shows_what_a_request_is_about() -> None:
    call = app_call("test_source", {**TEST, "expected_digest": "canary"})
    assert "canary" not in repr(call) + str(call)
