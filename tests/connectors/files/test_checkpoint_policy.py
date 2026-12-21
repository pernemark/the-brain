"""The checkpoint value, parsed and written (pure; ``docs/work/M04-6.md`` decision 7)."""

from __future__ import annotations

import pytest

from brain.connectors.files import checkpoint_policy
from brain.connectors.files.checkpoint_policy import PassState, format_state, parse

LONGEST = "9" * 20


def test_the_constants() -> None:
    assert checkpoint_policy.PREFIX == "fs1"
    assert checkpoint_policy.MAX_DIGITS == 20


@pytest.mark.parametrize(
    "value",
    [
        "fs0;1;-;",  # another version's prefix
        "fs2;1;-;",
        "FS1;1;-;",
        "fs1;1;-",  # three fields
        f"fs1;{LONGEST}9;-;",  # 21 digits
        f"fs1;-;{LONGEST}9;",
        "fs1;-;-;a",  # a cursor with no pass start
        "fs1;1;-;a",
        "fs1;01;-;",
        "fs1;+1;-;",
        "fs1;\uff11;-;",  # a non-ASCII digit (FULLWIDTH DIGIT ONE)
        "fs1;1;2;a//b",
        "fs1;1;2;%u0041",
    ],
)
def test_a_value_it_did_not_write_is_refused(value: str) -> None:
    assert parse(value) is None


@pytest.mark.parametrize(
    ("value", "state"),
    [
        ("fs1;-;-;", PassState(None, None, ())),
        (f"fs1;{LONGEST};-;", PassState(int(LONGEST), None, ())),
        (f"fs1;-;{LONGEST};a/%2E", PassState(None, int(LONGEST), ("a", "%2E"))),
        ("fs1;0;5;x;y", PassState(0, 5, ("x;y",))),
    ],
)
def test_a_value_it_wrote_round_trips(value: str, state: PassState) -> None:
    assert parse(value) == state
    assert format_state(state) == value
