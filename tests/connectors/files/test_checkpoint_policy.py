"""The checkpoint value, parsed and written (pure; ``docs/work/M04-6.md`` decision 7,
``docs/work/M04-8.md`` decision 3: the ``fs2`` form with the phase and the sweep cursor)."""

from __future__ import annotations

import pytest

from brain.connectors.files import checkpoint_policy, walk
from brain.connectors.files.checkpoint_policy import PassState, format_state, parse
from brain.core import connector_api

LONGEST = "9" * 20


def test_the_constants() -> None:
    assert checkpoint_policy.PREFIX == "fs2"
    assert checkpoint_policy.MAX_DIGITS == 20


@pytest.mark.parametrize(
    "value",
    [
        "fs1;-;-;",  # M04-6's form: a full pass
        "fs1;1;-;",
        "fs1;-;5;a",
        "fs0;1;-;w;",
        "FS2;1;-;w;",
        "fs2;1;-;w",  # four fields
        "fs2;1;-;",
        "fs2;1;2;x;",  # no such phase
        f"fs2;{LONGEST}9;-;w;",  # 21 digits
        f"fs2;-;{LONGEST}9;w;",
        "fs2;-;-;w;a",  # a cursor with no pass start
        "fs2;1;-;s;",  # a sweep with no pass start
        "fs2;1;-;m;",  # an incomplete walk with no pass start
        "fs2;1;-;r;",
        "fs2;1;2;M;",
        "fs2;1;-;s;fid:1",
        "fs2;01;-;w;",
        "fs2;+1;-;w;",
        "fs2;\uff11;-;w;",  # a non-ASCII digit (FULLWIDTH DIGIT ONE)
        "fs2;1;2;w;a//b",
        "fs2;1;2;w;%u0041",
        "fs2;1;2;s;" + "x" * 2049,  # a sweep cursor over MAX_KEY_BYTES
        "fs2;1;2;s;a\x00b",
    ],
)
def test_a_value_it_did_not_write_is_refused(value: str) -> None:
    assert parse(value) is None


@pytest.mark.parametrize(
    ("value", "state"),
    [
        ("fs2;-;-;w;", PassState(None, None)),
        (f"fs2;{LONGEST};-;w;", PassState(int(LONGEST), None)),
        (f"fs2;-;{LONGEST};w;a/%2E", PassState(None, int(LONGEST), "w", ("a", "%2E"))),
        ("fs2;0;5;w;x;y", PassState(0, 5, "w", ("x;y",))),
        ("fs2;0;5;s;", PassState(0, 5, "s")),
        ("fs2;0;5;s;fid:12", PassState(0, 5, "s", (), "fid:12")),
        ("fs2;-;5;s;a;b", PassState(None, 5, "s", (), "a;b")),
        ("fs2;0;5;m;", PassState(0, 5, "w", incomplete=True)),
        ("fs2;-;5;m;a/b", PassState(None, 5, "w", ("a", "b"), None, True)),
        ("fs2;0;5;r;", PassState(0, 5, "s", incomplete=True)),
        ("fs2;0;5;r;fid:12", PassState(0, 5, "s", (), "fid:12", True)),
    ],
)
def test_a_value_it_wrote_round_trips(value: str, state: PassState) -> None:
    assert parse(value) == state
    assert format_state(state) == value


def test_the_longest_checkpoints_fit() -> None:
    """Criterion 4: the deepest allowed path and the longest external id stay in 4096
    characters and pass the contract's bound."""
    segment = "a" * 63
    path = "/".join([segment] * (walk.MAX_PATH_CHARS // 64 - 1))
    path += "/" + "b" * (walk.MAX_PATH_CHARS - len(path) - 1)
    assert len(path) == walk.MAX_PATH_CHARS
    longest, cursor = int(LONGEST), tuple(path.split("/"))
    for incomplete in (False, True):
        for state in (
            PassState(longest, longest, "w", cursor, None, incomplete),
            PassState(longest, longest, "s", (), "x" * 2048, incomplete),
        ):
            value = format_state(state)
            assert len(value) <= 4096
            assert connector_api.text_ok(value, connector_api.MAX_CHECKPOINT_BYTES)
            assert parse(value) == state
