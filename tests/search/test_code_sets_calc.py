"""The sets asked about for the snapshots of a search (M08-26 criterion 2). Pure: no service."""

from __future__ import annotations

import random
from uuid import UUID

import pytest

from brain.search.code_sets_calc import Sets, sets_of

SMALL = 3
FILES = [UUID(int=number) for number in range(1, 40)]
Key = tuple[str, str]


def made(**snapshots: str) -> Sets[str]:
    """The sets of the snapshots of one repository, each file a letter."""
    held = {
        name: [FILES[ord(one) - ord("a")] for one in files] for name, files in snapshots.items()
    }
    return sets_of(held, lambda _: "r1", SMALL)


def asked(sets: Sets[str]) -> list[str]:
    """The sets, each as its letters in order."""
    return ["".join(sorted(chr(one.int - 1 + ord("a")) for one in part)) for part in sets.asked]


TABLE: dict[str, tuple[dict[str, str], list[str], dict[str, list[int]]]] = {
    "none": ({}, [], {}),
    "one snapshot": ({"old": "abcdef"}, ["abcdef"], {"old": [0]}),
    "one without files": ({"old": ""}, [], {"old": []}),
    "the same few files": ({"old": "abc", "new": "cba"}, ["abc"], {"old": [0], "new": [0]}),
    "the same many files": ({"old": "abcde", "new": "edcba"}, ["abcde"], {"old": [0], "new": [0]}),
    "nothing shared": (
        {"old": "abcde", "new": "fghij"},
        ["abcde", "fghij"],
        {"old": [0], "new": [1]},
    ),
    "as many shared as the bound": (
        {"old": "abcd", "new": "abce"},
        ["abcd", "abce"],
        {"old": [0], "new": [1]},
    ),
    "one more shared": (
        {"old": "abcde", "new": "abcdfg"},
        ["abcd", "e", "fg"],
        {"old": [0, 1], "new": [0, 2]},
    ),
    "the older inside the newer": (
        {"old": "abcd", "new": "abcdef"},
        ["abcd", "ef"],
        {"old": [0], "new": [0, 1]},
    ),
    "the newer inside the older": (
        {"old": "abcdef", "new": "abcd"},
        ["abcd", "ef"],
        {"old": [0, 1], "new": [0]},
    ),
    "a small one inside a large one": (
        {"old": "abc", "new": "abcdef"},
        ["abc", "abcdef"],
        {"old": [0], "new": [1]},
    ),
    "one of two without files": ({"old": "", "new": "abcd"}, ["abcd"], {"old": [], "new": [0]}),
    "both without files": ({"old": "", "new": ""}, [], {"old": [], "new": []}),
    "three snapshots": (
        {"old": "abcd", "new": "abcd", "newest": "abcde"},
        ["abcd", "abcd", "abcde"],
        {"old": [0], "new": [1], "newest": [2]},
    ),
}


@pytest.mark.parametrize("case", TABLE)
def test_the_sets_of_a_repository(case: str) -> None:
    snapshots, sets, parts = TABLE[case]
    found = made(**snapshots)
    assert asked(found) == sets
    assert {key: list(indexes) for key, indexes in found.parts.items()} == parts


def test_a_snapshot_is_whole_when_all_its_sets_are() -> None:
    found = made(old="abcde", new="abcdfg")
    assert asked(found) == ["abcd", "e", "fg"]
    answers = {
        (): [],
        (0,): [],
        (1, 2): [],
        (0, 1): ["old"],
        (0, 2): ["new"],
        (0, 1, 2): ["old", "new"],
    }
    assert {seen: found.whole(frozenset(seen)) for seen in answers} == answers


def test_a_snapshot_about_which_nothing_was_asked_is_not_whole() -> None:
    assert made(old="", new="abcd").whole(frozenset({0})) == ["new"]
    assert made(old="").whole(frozenset()) == []


def test_repositories_share_no_set() -> None:
    """The same files in two repositories: each has its own sets."""
    few, many = FILES[:2], FILES[:5]
    held: dict[Key, list[UUID]] = {
        ("r1", "old"): few,
        ("r2", "old"): many,
        ("r1", "new"): few,
        ("r2", "new"): many,
        ("r3", "new"): many,
    }
    found = sets_of(held, lambda key: key[0], SMALL)
    assert [len(part) for part in found.asked] == [2, 5, 5]
    assert found.whole({0, 2}) == [("r1", "old"), ("r1", "new"), ("r3", "new")]


@pytest.mark.parametrize("seed", range(20))
def test_the_answer_is_that_of_the_whole_snapshots(seed: int) -> None:
    """Over random snapshots, for any files that may be seen: the parts of a snapshot are apart
    from each other and together are the snapshot; none is empty; there are three sets only when
    more than the bound is shared; and the answer is that of one set for each snapshot."""
    rng = random.Random(seed)
    for _ in range(50):
        small = rng.randint(0, 6)
        pool = rng.sample(FILES, rng.randint(1, 12))
        held: dict[Key, list[UUID]] = {}
        for repo in range(rng.randint(1, 4)):
            for snapshot in rng.sample(["old", "new"], rng.randint(1, 2)):
                held[f"r{repo}", snapshot] = rng.sample(pool, rng.randint(0, len(pool)))
        found = sets_of(held, lambda key: key[0], small)
        assert all(found.asked)
        assert list(found.parts) == list(held)
        for key, files in held.items():
            parts = [found.asked[index] for index in found.parts[key]]
            assert sum(map(len, parts)) == len(files)
            assert {one for part in parts for one in part} == set(files)
        for name in {key[0] for key in held}:
            pair = [set(files) for key, files in held.items() if key[0] == name]
            own = {index for key in held if key[0] == name for index in found.parts[key]}
            shared = len(pair[0] & pair[-1]) if len(pair) == 2 else 0
            assert len(own) <= (3 if shared > small else 2)
        hidden = set(rng.sample(FILES, rng.randint(0, 3)))
        seen = {index for index, part in enumerate(found.asked) if not hidden & set(part)}
        assert found.whole(seen) == [
            key for key, files in held.items() if files and not hidden & set(files)
        ]
