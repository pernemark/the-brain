"""The changes of an ``edit`` as a person is shown them (``docs/work/M13-25.md`` criterion 3): a
table of pairs of settings, and pairs that are made up from a seed. Synthetic data only."""

from __future__ import annotations

import copy
import json
import random
import re
from typing import Any

import pytest

from brain.operations.settings_changes_calc import MAX_CHANGES, MAX_WHERE, changes

NONE = (None, None)
Found = list[tuple[str, str, Any, Any]]


def of(before: Any, after: Any, was: Any = NONE, now: Any = NONE) -> tuple[Found, int]:
    found, more = changes(before, after, was, now)
    return [(c["where"], c["kind"], c["before"], c["after"]) for c in found], more


def seeds(*names: str) -> dict[str, Any]:
    return {"seeds": list(names)}


TABLE: dict[str, tuple[Any, Any, Found]] = {
    "added": ({}, {"a": 1}, [("settings.a", "added", None, 1)]),
    "removed": ({"a": 1}, {}, [("settings.a", "removed", 1, None)]),
    "changed": ({"a": 1}, {"a": 2}, [("settings.a", "changed", 1, 2)]),
    "true is not 1": ({"a": True}, {"a": 1}, [("settings.a", "changed", True, 1)]),
    "1 is not 1.0": ({"a": 1}, {"a": 1.0}, [("settings.a", "changed", 1, 1.0)]),
    "null is not missing": ({}, {"a": None}, [("settings.a", "added", None, None)]),
    "missing is not null": ({"a": None}, {}, [("settings.a", "removed", None, None)]),
    "into a nested object": ({"o": {}}, {"o": {"k": 1}}, [("settings.o.k", "added", None, 1)]),
    "out of a nested object": ({"o": {"k": 1}}, {"o": {}}, [("settings.o.k", "removed", 1, None)]),
    "in a nested object": ({"o": {"k": 1}}, {"o": {"k": 2}}, [("settings.o.k", "changed", 1, 2)]),
    "in front": (
        seeds("a", "b"),
        seeds("x", "a", "b"),
        [("settings.seeds[0]", "added", None, "x")],
    ),
    "in the middle": (
        seeds("a", "b"),
        seeds("a", "x", "b"),
        [("settings.seeds[1]", "added", None, "x")],
    ),
    "at the end": (seeds("a"), seeds("a", "x"), [("settings.seeds[1]", "added", None, "x")]),
    "taken out": (
        seeds("a", "x", "b"),
        seeds("a", "b"),
        [("settings.seeds[1]", "removed", "x", None)],
    ),
    "exchanged": (
        seeds("a", "b"),
        seeds("b", "a"),
        [("settings.seeds[0]", "changed", "a", "b"), ("settings.seeds[1]", "changed", "b", "a")],
    ),
    "a hidden value": ({"token": "***"}, {"token": "***"}, []),
    "another order of keys": ({"a": 1, "b": 2}, {"b": 2, "a": 1}, []),
}


@pytest.mark.parametrize("name", TABLE)
def test_a_pair_of_settings(name: str) -> None:
    before, after, expected = TABLE[name]
    assert of(before, after) == (expected, 0)


def test_both_schedules() -> None:
    found = of({}, {}, ("1 * * * *", None), (None, "2 * * * *"))
    assert found == (
        [
            ("schedule", "changed", "1 * * * *", None),
            ("reconcile_schedule", "changed", None, "2 * * * *"),
        ],
        0,
    )


@pytest.mark.parametrize("count", [MAX_CHANGES, MAX_CHANGES + 1])
def test_how_many_are_listed(count: int) -> None:
    found, more = of({}, {f"k{n:04}": n for n in range(count)})
    assert (len(found), more) == (MAX_CHANGES, count - MAX_CHANGES)


def test_a_long_place_is_cut() -> None:
    ((where, *_),), _ = of({}, {"k" * (MAX_WHERE + 1): 1})
    assert len(where) == MAX_WHERE


# --- generated ------------------------------------------------------------------------------------

_PLACE = re.compile(r"\.([^.\[]+)|\[(\d+)\]")


def made(random_: random.Random, depth: int) -> Any:
    kinds = 7 if depth < 3 else 5
    kind = random_.randrange(kinds)
    if kind < 5:
        return [None, True, 1, 1.0, random_.choice("abc")][kind]
    if kind == 5:
        return {
            key: made(random_, depth + 1) for key in random_.sample("vwxyz", random_.randrange(4))
        }
    return [made(random_, depth + 1) for _ in range(random_.randrange(5))]


def settings_of(random_: random.Random) -> dict[str, Any]:
    return {key: made(random_, 1) for key in random_.sample("abcdef", random_.randrange(5))}


def applied(before: dict[str, Any], found: list[dict[str, Any]]) -> Any:
    """``before`` with the changes. In a list, what is removed is taken out from its end, so that
    the places before it stay."""
    result: Any = {"settings": copy.deepcopy(before)}
    removed: list[tuple[Any, Any]] = []
    for change in found:
        path: list[Any] = ["settings"]
        for key, place in _PLACE.findall(change["where"].removeprefix("settings")):
            path.append(key if key else int(place))
        at = result
        for part in path[:-1]:
            at = at[part]
        last = path[-1]
        if change["kind"] == "removed":
            removed.append((at, last))
        elif change["kind"] == "added" and isinstance(at, list):
            at.insert(last, change["after"])
        else:
            at[last] = change["after"]
    for at, last in reversed(removed):
        del at[last]
    return result["settings"]


@pytest.mark.parametrize("seed", range(5))
def test_the_changes_of_the_shown_settings_give_the_proposed(seed: int) -> None:
    random_ = random.Random(seed)
    for _ in range(300):
        before, after = settings_of(random_), settings_of(random_)
        found, more = changes(before, after, NONE, NONE)
        if more == 0:
            result = applied(before, found)
            assert json.dumps(result, sort_keys=True) == json.dumps(after, sort_keys=True), (
                before,
                after,
            )
