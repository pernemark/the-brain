"""M05-1 criterion 9: no connector text anywhere it could leak. Synthetic canary payloads only."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from tests.connectors.github.hostile import HOSTILE, Case
from tests.connectors.github.support import (
    CANARY,
    HOST,
    ORG_ID,
    ORG_REPO_ID,
    canary_strings,
    evaluate,
    fixture_grants,
    from_raw,
    principals,
    raw_org,
)

from brain.connectors.github import MESSAGES, Listing, TeamTree
from brain.connectors.github.records_policy import read_repository
from brain.core.connector_api import PermissionUnknown

PACKAGE_LOGGER = "brain.connectors.github"
# Values of the fixtures that must not appear in any message or repr.
IDS = ("1001", "500", "7", "10")


def canary_case(case: Case) -> dict[str, Any]:
    return case(canary=True)


def failure(inputs: dict[str, Any]) -> PermissionUnknown:
    with pytest.raises(PermissionUnknown) as raised:
        evaluate(inputs)
    assert type(raised.value) is PermissionUnknown
    return raised.value


def test_no_log_records(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with caplog.at_level(logging.DEBUG):
        assert principals(evaluate(from_raw(canary_strings(raw_org())))) == fixture_grants()
        for case in HOSTILE.values():
            failure(canary_case(case))
    assert not [r for r in caplog.records if r.name.startswith(PACKAGE_LOGGER)]
    assert not [r for r in caplog.records if CANARY in r.getMessage()]


@pytest.mark.parametrize("case", HOSTILE.values(), ids=HOSTILE.keys())
def test_exception_text_fixed(case: Case) -> None:
    error = failure(canary_case(case))
    assert str(error) in MESSAGES
    assert error.args == (str(error),)
    for text in (str(error), repr(error), repr(error.args)):
        assert CANARY not in text
        assert HOST not in text
        assert "example.test" not in text
        assert "synthetic" not in text
        assert "1/../" not in text
        assert not any(char.isdigit() for char in text)  # no id, no number of any kind


@pytest.mark.parametrize("case", HOSTILE.values(), ids=HOSTILE.keys())
def test_no_chained_exception(case: Case) -> None:
    error = failure(case())
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__ is False


def test_reprs_hide_values() -> None:
    raw = canary_strings(raw_org())
    inputs = from_raw(raw)
    evidence = evaluate(inputs)
    values = [
        inputs["collaborators"],
        inputs["teams"],
        inputs["team_tree"],
        read_repository(raw["repository"], ORG_REPO_ID),
        evidence,
        Listing((item for item in [raw]), True),
        TeamTree(ORG_ID, None),
    ]
    for value in values:
        text = repr(value)
        assert CANARY not in text
        assert HOST not in text
        assert not any(number in text for number in IDS), text
