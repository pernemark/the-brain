"""M05-1 criterion 3: the strict reader of decoded REST records. Synthetic payloads only."""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import pytest

from brain.connectors.github import MAX_ENTRIES, MESSAGES, Listing, TeamTree
from brain.connectors.github.access_policy import collaborator_readers, team_answers
from brain.connectors.github.records_policy import read_repository
from brain.connectors.github.team_tree_policy import read_tree
from brain.connectors.github.unknown_policy import LISTING, LISTING_SIZE, OTHER_ORG
from brain.core.connector_api import PermissionUnknown
from tests.connectors.github.support import (
    CANARY,
    ORG_ID,
    ORG_REPO_ID,
    canary_strings,
    collaborator,
    evaluate,
    fixture_grants,
    from_raw,
    listing,
    org_inputs,
    principals,
    raw_org,
    repo_team,
    tree,
    tree_entry,
    user,
)


class StrSubclass(str):
    pass


class DictSubclass(dict[str, Any]):
    pass


class ListSubclass(list[Any]):
    pass


def unknown(inputs: dict[str, Any]) -> str:
    with pytest.raises(PermissionUnknown) as raised:
        evaluate(inputs)
    assert type(raised.value) is PermissionUnknown
    message = str(raised.value)
    assert message in MESSAGES
    return message


# Every required field the reader reads, as a path into `raw_org()`.
INT_FIELDS = [
    ("repository", "id"),
    ("repository", "owner", "id"),
    ("collaborators", 0, "id"),
    ("teams", 0, "id"),
    ("team_tree", 1, "id"),
    ("team_tree", 1, "parent", "id"),
]
BOOL_FIELDS = [
    ("repository", "private"),
    ("repository", "disabled"),
    ("collaborators", 0, "permissions", "pull"),
    ("teams", 0, "permissions", "pull"),
]
STR_FIELDS = [
    ("repository", "owner", "type"),
    ("repository", "visibility"),
    ("collaborators", 0, "type"),
    ("collaborators", 0, "role_name"),
    ("teams", 0, "permission"),
]
DICT_FIELDS = [
    ("repository",),
    ("repository", "owner"),
    ("collaborators", 0),
    ("collaborators", 0, "permissions"),
    ("teams", 0),
    ("teams", 0, "permissions"),
    ("team_tree", 1),
    ("team_tree", 1, "parent"),
]


def replaced(path: tuple[Any, ...], make: Any) -> dict[str, Any]:
    raw = raw_org()
    holder: Any = raw
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = make(holder[path[-1]])
    return from_raw(raw)


def cases() -> list[Any]:
    found: list[Any] = []
    for path in INT_FIELDS:
        name = "/".join(map(str, path))
        found += [
            pytest.param(path, lambda v: True, id=f"{name}:true"),
            pytest.param(path, lambda v: float(v), id=f"{name}:float"),
            pytest.param(path, lambda v: str(v), id=f"{name}:str"),
            pytest.param(path, lambda v: StrSubclass(v), id=f"{name}:str-subclass"),
            pytest.param(path, lambda v: DictSubclass(id=v), id=f"{name}:dict-subclass"),
        ]
    for path in BOOL_FIELDS:
        name = "/".join(map(str, path))
        found += [
            pytest.param(path, lambda v: int(v), id=f"{name}:int"),
            pytest.param(path, lambda v: "true" if v else "false", id=f"{name}:str"),
            pytest.param(path, lambda v: None, id=f"{name}:null"),
            pytest.param(path, lambda v: DictSubclass(), id=f"{name}:dict-subclass"),
        ]
    for path in STR_FIELDS:
        name = "/".join(map(str, path))
        found += [
            pytest.param(path, lambda v: True, id=f"{name}:true"),
            pytest.param(path, lambda v: [v], id=f"{name}:list"),
            pytest.param(path, lambda v: StrSubclass(v), id=f"{name}:str-subclass"),
            pytest.param(path, lambda v: DictSubclass(), id=f"{name}:dict-subclass"),
        ]
    for path in DICT_FIELDS:
        name = "/".join(map(str, path))
        found += [
            pytest.param(path, lambda v: DictSubclass(v), id=f"{name}:dict-subclass"),
            pytest.param(path, lambda v: list(v.items()), id=f"{name}:list"),
            pytest.param(path, lambda v: True, id=f"{name}:true"),
            pytest.param(path, lambda v: StrSubclass("x"), id=f"{name}:str-subclass"),
        ]
    return found


@pytest.mark.parametrize(("path", "make"), cases())
def test_exact_types(path: tuple[Any, ...], make: Any) -> None:
    assert principals(evaluate(from_raw(raw_org()))) == fixture_grants()
    unknown(replaced(path, make))


@pytest.mark.parametrize("missing", [*INT_FIELDS, *BOOL_FIELDS, ("repository", "owner")])
def test_required_fields_missing(missing: tuple[Any, ...]) -> None:
    raw = raw_org()
    holder: Any = raw
    for key in missing[:-1]:
        holder = holder[key]
    del holder[missing[-1]]
    if missing[-1] == "pull":
        holder["other"] = True
    unknown(from_raw(raw))


@pytest.mark.parametrize("which", ["collaborators", "teams", "team_tree"])
@pytest.mark.parametrize("complete", [False, 1, "true", None])
def test_incomplete_listing(which: str, complete: Any) -> None:
    raw = raw_org()
    inputs = from_raw(raw)
    if which == "team_tree":
        inputs["team_tree"] = TeamTree(ORG_ID, Listing(raw["team_tree"], complete))
    else:
        inputs[which] = Listing(raw[which], complete)
    assert unknown(inputs) == LISTING


@pytest.mark.parametrize(
    "entries",
    [
        pytest.param(lambda v: (item for item in v), id="generator"),
        pytest.param(lambda v: ListSubclass(v), id="list-subclass"),
        pytest.param(
            lambda v: DictSubclass({str(i): e for i, e in enumerate(v)}), id="dict-subclass"
        ),
        pytest.param(lambda v: dict(enumerate(v)), id="dict"),
        pytest.param(lambda v: iter(v), id="iterator"),
        pytest.param(lambda v: frozenset(), id="frozenset"),
        pytest.param(lambda v: None, id="none"),
    ],
)
@pytest.mark.parametrize("which", ["collaborators", "teams", "team_tree"])
def test_entries_container(which: str, entries: Any) -> None:
    raw = raw_org()
    inputs = from_raw(raw)
    if which == "team_tree":
        inputs["team_tree"] = TeamTree(ORG_ID, Listing(entries(raw["team_tree"]), True))
    else:
        inputs[which] = Listing(entries(raw[which]), True)
    unknown(inputs)


def test_tuple_entries_accepted() -> None:
    raw = raw_org()
    inputs = from_raw(raw)
    inputs["collaborators"] = Listing(tuple(raw["collaborators"]), True)
    assert principals(evaluate(inputs)) == fixture_grants()


@pytest.mark.parametrize("which", ["collaborators", "teams", "team_tree"])
def test_listing_not_a_listing(which: str) -> None:
    raw = raw_org()
    inputs = from_raw(raw)
    inputs[which] = raw[which]  # a bare list, not a Listing / TeamTree
    unknown(inputs)


@pytest.mark.parametrize("other", [ORG_REPO_ID + 1, 1, 2**63 - 1])
def test_other_repository(other: int) -> None:
    assert unknown(org_inputs() | {"repository_id": other}) in MESSAGES
    raw = raw_org()
    raw["repository"]["id"] = other
    unknown(from_raw(raw))


@pytest.mark.parametrize("org_id", [ORG_ID + 1, 9, 2**63 - 1])
def test_tree_of_other_org(org_id: int) -> None:
    inputs = org_inputs()
    inputs["team_tree"] = tree(raw_org()["team_tree"], org_id)
    assert unknown(inputs) == OTHER_ORG


@pytest.mark.parametrize("org_id", [True, "500", 0, None])
def test_tree_org_id_invalid(org_id: Any) -> None:
    inputs = org_inputs()
    inputs["team_tree"] = tree(raw_org()["team_tree"], org_id)
    unknown(inputs)


def test_listing_bound() -> None:
    entry = collaborator(7)
    at_bound = [entry] * MAX_ENTRIES
    over = [entry] * (MAX_ENTRIES + 1)
    inputs = org_inputs()
    inputs["collaborators"] = listing(at_bound)
    assert user(7) in principals(evaluate(inputs))
    inputs["collaborators"] = listing(over)
    assert unknown(inputs) == LISTING_SIZE
    tree_at = [*raw_org()["team_tree"]] + [tree_entry(13, 12)] * (MAX_ENTRIES - 9)
    assert len(tree_at) == MAX_ENTRIES
    inputs = org_inputs()
    inputs["team_tree"] = tree(tree_at)
    assert principals(evaluate(inputs)) == fixture_grants()
    inputs["team_tree"] = tree([*tree_at, tree_entry(13, 12)])
    assert unknown(inputs) == LISTING_SIZE


def test_duplicate_entries() -> None:
    inputs = org_inputs()
    inputs["collaborators"] = listing([collaborator(7), collaborator(7), collaborator(8)])
    inputs["teams"] = listing([repo_team(10), repo_team(10)])
    inputs["team_tree"] = tree([tree_entry(10, None), tree_entry(10, None)])
    assert principals(evaluate(inputs)) == {user(7), user(8), "github:team/github.com/10"}
    conflicting = [
        ("collaborators", [collaborator(7), collaborator(7, role=None, pull=False)]),
        ("collaborators", [collaborator(7, role=None, pull=False), collaborator(7)]),
        ("collaborators", [collaborator(7), collaborator(7, kind="Bot")]),
        ("teams", [repo_team(10), repo_team(10, role=None, pull=False)]),
        ("teams", [repo_team(10, role=None, pull=False), repo_team(10)]),
    ]
    for which, entries in conflicting:
        bad = org_inputs()
        bad["team_tree"] = tree([tree_entry(10, None)])
        bad["teams"] = listing([repo_team(10)])
        bad[which] = listing(entries)
        unknown(bad)


def strings_of(value: Any) -> list[str]:
    found = [repr(value), str(value)]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        for field in dataclasses.fields(value):
            found += strings_of(getattr(value, field.name))
    elif isinstance(value, dict):
        for key, item in value.items():
            found += strings_of(key) + strings_of(item)
    elif isinstance(value, frozenset | set | tuple | list):
        for item in value:
            found += strings_of(item)
    return found


def test_ignored_fields_not_kept() -> None:
    raw = canary_strings(raw_org())
    assert CANARY in str(raw)
    returned = [
        read_repository(raw["repository"], ORG_REPO_ID),
        collaborator_readers(listing(raw["collaborators"])),
        team_answers(listing(raw["teams"])),
        read_tree(tree(raw["team_tree"]), ORG_ID),
    ]
    for value in returned:
        for text in strings_of(value):
            assert CANARY not in text
    # The canary payload maps exactly like the original: the replaced strings are not read.
    assert principals(evaluate(from_raw(raw))) == fixture_grants()
    for record in (read_repository(raw_org()["repository"], ORG_REPO_ID),):
        assert str(ORG_REPO_ID) not in repr(record)
        assert str(ORG_ID) not in repr(record)


def test_payload_not_mutated() -> None:
    raw = raw_org()
    before = copy.deepcopy(raw)
    evaluate(from_raw(raw))
    assert raw == before
