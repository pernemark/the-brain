"""The contract's examples (``docs/work/M13-9.md`` criterion 14)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.console import contract_check as contract
from tests.console.fake import FakeConsole
from tests.console.stub import Request

EXAMPLES = Path(__file__).parent / "contract"
FILES = sorted(EXAMPLES.glob("*.json"))


def example(name: str) -> dict[str, Any]:
    value: dict[str, Any] = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
    return value


def found(value: dict[str, Any]) -> list[str]:
    return contract.problems(value["request"], value["status"], value["body"])


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_an_example_keeps_to_the_contract(path: Path) -> None:
    value = example(path.stem)
    assert set(value) == {"request", "status", "body"}
    assert found(value) == []


def test_every_answer_and_every_enumerated_value_has_an_example() -> None:
    examples = [example(path.stem) for path in FILES]
    good = {(e["request"], e["status"]) for e in examples if e["status"] < 400}
    assert good == {(line, status) for line, (status, _) in contract.ANSWERS.items()}
    errors = [e["body"]["error"] for e in examples if e["status"] >= 400]
    assert {(e["status"], e["body"]["error"]["code"]) for e in examples if e["status"] >= 400} == {
        (status, code) for status, codes in contract.CODES.items() for code in codes
    }
    assert {error["field"] for error in errors} == {None, *contract.FIELDS}
    text = json.dumps(examples)
    for key, values in (
        ("state", contract.STATES),
        ("credential_state", contract.CREDENTIAL_STATES),
        ("kind", contract.KINDS),
        ("status", contract.STATUSES),
        ("failed_call", contract.CALLS),
        ("failed_code", contract.FAILURES),
    ):
        for value in values:
            assert f'"{key}": "{value}"' in text, (key, value)
    outcomes = {
        key for e in examples if "report" in e["body"] for key in e["body"]["report"]["outcomes"]
    }
    assert outcomes == set(contract.OUTCOMES)
    for key in ("queued", "passed", "credentials_left", "credential_entry", "stored"):
        assert f'"{key}": true' in text
        assert f'"{key}": false' in text
    assert '"stored": null' in text


def _set(*path: str | int, to: Any) -> Callable[[dict[str, Any]], None]:
    def change(value: dict[str, Any]) -> None:
        at: Any = value["body"]
        for step in path[:-1]:
            at = at[step]
        at[path[-1]] = to

    return change


def _drop(*path: str | int) -> Callable[[dict[str, Any]], None]:
    def change(value: dict[str, Any]) -> None:
        at: Any = value["body"]
        for step in path[:-1]:
            at = at[step]
        del at[path[-1]]

    return change


@pytest.mark.parametrize(
    ("name", "change"),
    [
        ("list", _drop("sources", 0, "schedule")),
        ("list", _drop("sources", 0, "settings_digest")),
        ("list", _set("sources", 0, "settings_digest", to="")),
        ("list", _set("sources", 0, "settings_digest", to=None)),
        ("list-unreadable", _set("sources", 0, "credential_state", to="ready")),
        ("list", _set("sources", 0, "extra", to=1)),
        ("list", _set("sources", 0, "state", to="paused")),
        ("list", _set("sources", 0, "credential_state", to="unknown")),
        ("list", _set("sources", 0, "id", to="1")),
        ("list", _set("sources", 0, "last_sync_success_at", to="2026-12-22 14:30")),
        ("list", _set("sources", 0, "last_sync", "status", to="done")),
        ("list", _set("sources", 0, "last_sync", "kind", to="full")),
        ("list", _set("sources", 0, "removed_at", to="2026-12-22T14:30:00Z")),
        ("list", _set("now", to="2026-12-22T14:30:00+01:00")),
        ("list", _set("connector_types", to=["web", "files"])),
        ("list", lambda value: value["body"]["sources"].reverse()),
        ("list", _set("credential_entry", to="yes")),
        ("detail-on", _set("source", "references", 0, "stored", to=True)),
        ("detail-on", _set("source", "references", to=[])),
        ("detail-on", _set("source", "runs_limit", to=1)),
        ("detail-on", lambda value: value["body"]["source"]["runs"].reverse()),
        ("detail-on", _set("source", "credentials_left", to=True)),
        ("detail-on", _set("source", "settings_digest", to="")),
        ("detail-outdated", _set("source", "settings_digest", to=None)),
        ("detail-on", _set("source", "credential_state", to="not_needed")),
        ("disabled", _set("source", "next_sync_at", to="2026-12-22T14:51:00Z")),
        ("detail-outdated", _set("source", "settings", "token_ref", to="ui.0.token")),
        ("test-passed", _set("report", "failed_code", to="timeout")),
        ("test-failed-page", _set("report", "failed_code", to="Timeout")),
        ("test-failed-page", _set("report", "failed_call", to="fetch")),
        ("test-failed-page", _set("report", "items", to={"available": None})),
        ("test-failed-items", _set("report", "outcomes", to={"title": 1})),
        ("sync-queued", _set("queued", to="yes")),
        ("refused-changed", _set("error", "code", to="not_found")),
        ("refused-invalid-name", _set("error", "field", to="id")),
        ("refused-invalid-name", _set("error", "message", to="")),
        ("sync-queued", lambda value: value.update(status=200)),
        ("sync-queued", lambda value: value.update(request="GET api/other")),
    ],
)
def test_a_changed_copy_is_refused(name: str, change: Callable[[dict[str, Any]], None]) -> None:
    value = example(name)
    changed = copy.deepcopy(value)
    change(changed)
    assert changed != value
    assert found(changed) != []


def test_bytes_that_are_not_json_are_refused() -> None:
    assert contract.problems_of("GET api/sources", 200, b"\xff") != []
    data = json.dumps(example("list")["body"]).encode()
    assert contract.problems_of("GET api/sources", 200, data) == []


def test_the_fake_console_keeps_to_the_contract() -> None:
    """The tests' own server answers as the contract says, so the page is tested against it."""
    fake = FakeConsole()
    row = fake.row("platform-repos")
    same = {"expected_digest": row.digest}
    settings = {
        "schedule": row.schedule,
        "reconcile_schedule": row.reconcile_schedule,
        "settings": row.settings,
    }
    new = {**settings, "name": "new", "connector_type": "github"}
    one = "api/sources/{id}"
    for line, body in (
        ("GET api/sources", None),
        (f"GET {one}", None),
        ("POST api/sources", new),
        (f"PUT {one}", {**same, **settings}),
        (f"PUT {one}/credentials/token", {**same, "value": "x"}),
        (f"POST {one}/approve", {**same, "references": ["console:token"]}),
        (f"POST {one}/test", same),
        (f"POST {one}/enable", same),
        (f"POST {one}/disable", {}),
        (f"POST {one}/sync", {}),
        (f"DELETE {one}", None),
    ):
        method, path = line.split(" ")
        data = b"" if body is None else json.dumps(body).encode()
        answer = fake(Request(method, path.replace("{id}", row.id), {}, data))
        named = line.replace("credentials/token", "credentials/{field}")
        assert contract.problems_of(named, answer.status, answer.data) == [], line
    # Two requests take the digest, and two do not, as the server has it.
    row.state, row.removed_at = "on", None
    for action, wrong in (("test", {}), ("enable", {}), ("disable", same), ("sync", same)):
        answer = fake(
            Request("POST", f"api/sources/{row.id}/{action}", {}, json.dumps(wrong).encode())
        )
        assert answer.status == 422
