"""The body of a console request and the JSON of a refusal (M13-6 criterion 3, decisions 4 and 5),
without an app. Synthetic data only."""

from __future__ import annotations

import json
import secrets
from typing import Any

import pytest

from brain.core.secret_refs import Secret
from brain.operations import console_body_policy as rules
from brain.operations.onboard_source import (
    INVALID,
    NAME_TAKEN,
    NOT_FOUND,
    NOT_READY,
    OTHER_TYPE,
    REMOVED,
    Refused,
)
from tests.console.contract_check import problems

SCHEDULES: dict[str, Any] = {"schedule": None, "reconcile_schedule": "0 2 * * *"}
GOOD: dict[str, dict[str, Any]] = {
    rules.ADD: {"name": "n", "connector_type": "web", "settings": {"a": [1, None]}, **SCHEDULES},
    rules.EDIT: {"expected_digest": "d", "settings": {}, **SCHEDULES},
    rules.CREDENTIAL: {"expected_digest": "d", "value": "v"},
    rules.APPROVE: {"expected_digest": "d", "references": ["a", "console:b"]},
    rules.TEST: {"expected_digest": "d"},
    rules.ENABLE: {"expected_digest": "d"},
    rules.DISABLE: {},
    rules.SYNC: {},
}
# The five requests by which the mark of settings that nobody has confirmed goes (M13-31).
SHOWS = (rules.EDIT, rules.CREDENTIAL, rules.APPROVE, rules.TEST, rules.ENABLE)

STATED = (rules.EDIT, rules.CREDENTIAL, rules.APPROVE, rules.ENABLE)  # M13-40


def refused(action: str, raw: bytes) -> Refused:
    with pytest.raises(Refused) as found:
        rules.parse(action, raw)
    assert found.value.code == INVALID
    assert found.value.__context__ is None
    return found.value


@pytest.mark.parametrize("action", GOOD)
def test_the_contracts_body_is_accepted(action: str) -> None:
    found = rules.parse(action, json.dumps(GOOD[action]).encode())
    if action in SHOWS:
        assert found.pop(rules.SHOWN) is False  # left out, as by an older page
    if action == rules.CREDENTIAL:
        value = found.pop("value")
        assert type(value) is Secret
        assert value.reveal() == "v"
        assert found == {"expected_digest": "d"}
    else:
        assert found == GOOD[action]


@pytest.mark.parametrize("action", [*GOOD, rules.CHECK, rules.REMOVE])
def test_whether_it_was_shown_is_true_false_or_left_out(action: str) -> None:
    good = GOOD.get(action, GOOD[rules.ADD] if action == rules.CHECK else {})
    for value in (True, False):
        raw = json.dumps({**good, rules.SHOWN: value}).encode()
        if action in SHOWS:
            assert rules.parse(action, raw)[rules.SHOWN] is value
        else:
            assert refused(action, raw).field is None
    others: list[object] = [None, 0, 1, "true", [], {}]
    for wrong in others:
        assert refused(action, json.dumps({**good, rules.SHOWN: wrong}).encode()).field is None


@pytest.mark.parametrize("action", [*GOOD, rules.CHECK, rules.REMOVE])
def test_the_state_that_was_shown_is_text_in_the_four_that_compare_it(action: str) -> None:
    """Left out it stays away: a person's request is ``changed`` then (M13-40 criterion 6)."""
    good = GOOD.get(action, GOOD[rules.ADD] if action == rules.CHECK else {})
    raw = json.dumps({**good, rules.SHOWN_STATE: "s"}).encode()
    if action in STATED:
        assert rules.parse(action, raw)[rules.SHOWN_STATE] == "s"
        assert rules.SHOWN_STATE not in rules.parse(action, json.dumps(good).encode())
    else:
        assert refused(action, raw).field is None
    others: list[object] = [None, 0, True, [], {}]
    for wrong in others:
        assert refused(action, json.dumps({**good, rules.SHOWN_STATE: wrong}).encode()).field is (
            None
        )


@pytest.mark.parametrize("action", GOOD)
def test_what_is_no_request_is_refused_without_a_field_or_a_word_of_it(action: str) -> None:
    mark = f"canary{secrets.token_hex(6)}"
    good = json.dumps(GOOD[action])
    bad: list[bytes] = [
        b"",
        b"null",
        b"[]",
        b'"text"',
        b"{",
        b"{}{}",
        b"\xff{}",
        "\ufeff{}".encode(),
        good.encode("utf-16"),
        b"[" * 200_000,
        b'{"a":' * 100_000,
        b'{"n": NaN}',
        b'{"n": -Infinity}',
        b'{"n": ' + b"9" * 5000 + b"}",
        json.dumps({**GOOD[action], mark: mark}).encode(),
    ]
    for key in GOOD[action]:
        bad.append(json.dumps({k: v for k, v in GOOD[action].items() if k != key}).encode())
        twice = json.dumps(GOOD[action][key])
        bad.append(f'{{"{key}": {twice}, {good[1:]}'.encode())
    for raw in bad:
        found = refused(action, raw)
        assert found.field is None, raw[:60]
        assert mark not in str(found)


def test_a_key_twice_at_any_depth_is_refused() -> None:
    raw = json.dumps({**GOOD[rules.ADD], "settings": 7})
    for inner in (
        '{"a": 1, "a": 1}',
        '{"in": [{"b": {"c": 1, "c": 2}}]}',
        '{"a": 1, "\\u0061": 2}',
    ):
        assert refused(rules.ADD, raw.replace("7", inner).encode()).field is None


@pytest.mark.parametrize(
    ("action", "key", "values", "field"),
    [
        (rules.ADD, "name", [None, 7, ["n"]], "name"),
        (rules.ADD, "connector_type", [None, {}], "connector_type"),
        (rules.ADD, "schedule", [7, False, {}], "schedule"),
        (rules.EDIT, "reconcile_schedule", [7, False, []], "reconcile_schedule"),
        (rules.EDIT, "settings", [None, [], "x"], "settings"),
        (rules.EDIT, "expected_digest", [None, 7], None),
        (rules.TEST, "expected_digest", [None, 7, ["d"]], None),
        (rules.ENABLE, "expected_digest", [None, True, {}], None),
        (rules.CREDENTIAL, "value", [None, 7, ["v"]], "value"),
        (rules.APPROVE, "references", [None, "a", {}, ["a", None], [7]], "references"),
        (rules.APPROVE, "expected_digest", [None, {}], None),
    ],
)
def test_a_value_of_a_wrong_type_names_its_field(
    action: str, key: str, values: list[Any], field: str | None
) -> None:
    for value in values:
        found = refused(action, json.dumps({**GOOD[action], key: value}).encode())
        assert found.field == field


def test_every_refusal_is_one_of_the_contract() -> None:
    line = "GET api/sources"
    expected = {
        NOT_FOUND: 404,
        NAME_TAKEN: 409,
        rules.CHANGED: 409,
        REMOVED: 409,
        NOT_READY: 409,
        rules.NOT_ON: 409,
        rules.ENTRY_OFF: 409,
        rules.TOO_LARGE: 413,
        INVALID: 422,
    }
    for code, status in expected.items():
        for field in (None, "config", "name", "other"):
            found, content = rules.refusal(rules.EDIT, Refused(code, "text", field=field))
            assert found == status
            assert problems(line, status, content) == []
            wanted = {"config": "settings", "name": "name"}.get(field or "")
            assert content["error"]["field"] == wanted


def test_a_source_added_by_somebody_else_meanwhile_takes_the_name() -> None:
    for code in (OTHER_TYPE, REMOVED):
        status, content = rules.refusal(rules.ADD, Refused(code, "text", field="connector_type"))
        assert (status, content["error"]["code"]) == (409, NAME_TAKEN)
        assert content["error"]["field"] == "name"
    with pytest.raises(KeyError):  # nothing the contract does not have is answered
        rules.refusal(rules.EDIT, Refused(OTHER_TYPE, "text"))
