"""Parser of the Confluence view-restriction object (M06-1 criterion 8).

Synthetic payloads in the shape of the public Confluence Data Center REST documentation: the page
"Confluence Server REST API" (the REST API reference of Confluence Data Center 7.19), resource
``content/{id}/restriction``, method "By operation" (``GET .../restriction/byOperation``), whose
response is a map from operation key to a content restriction holding ``operation`` and
``restrictions`` with ``user`` and ``group``. The list wrappers (``results``, ``start``, ``limit``,
``size``, ``_links.next``) are the API's standard paged-list shape. The map's own ``_links`` and
``_expandable`` keys are metadata, not operations. Users and groups are invented.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from brain.connectors.confluence import (
    NO_RESTRICTION,
    Grants,
    UserGrant,
    parse_restrictions,
    with_user_states,
)
from brain.core.connector_api import PermissionUnknown
from tests.connectors.confluence.builders import state


def listing(results: list[Any], **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"results": results, "start": 0, "limit": 100, "size": len(results)}
    body.update(extra)
    return body


def payload(users: list[Any], groups: list[Any], **extra: Any) -> dict[str, Any]:
    return {
        "read": {
            "operation": "read",
            "restrictions": {"user": listing(users), "group": listing(groups)},
            "_expandable": {"content": "/rest/api/content/100"},
        },
        "update": {
            "operation": "update",
            "restrictions": {
                "user": listing([]),
                "group": listing([{"type": "group", "name": "editors"}]),
            },
        },
        "_links": {"base": "https://wiki.example.org", "context": ""},
        **extra,
    }


ALICE = {"type": "known", "username": "alice", "userKey": "8a7f-0001", "displayName": "Alice"}


def test_documented_shape() -> None:
    parsed = parse_restrictions(
        payload(
            [ALICE, {"type": "known", "username": "nokey"}, {"type": "anonymous"}],
            [{"type": "group", "name": "Dev-Team"}, {"type": "group", "name": "ß-Gruppe"}],
        )
    )
    assert type(parsed) is Grants
    assert parsed.users == (UserGrant("8a7f-0001", None), UserGrant(None, None))
    assert parsed.groups == ("dev-team", "ß-gruppe")
    assert parsed.complete is True
    assert parsed.unknown_entries == 0
    odd = parse_restrictions(payload([{"type": "app"}], [{"type": "role", "name": "x"}]))
    assert type(odd) is Grants
    assert odd.unknown_entries == 2
    assert odd.users == ()


def test_empty_read_is_no_restriction() -> None:
    assert parse_restrictions(payload([], [])) is NO_RESTRICTION
    only_update = payload([], [])
    only_update["update"]["restrictions"]["user"] = listing([ALICE])
    assert parse_restrictions(only_update) is NO_RESTRICTION


@pytest.mark.parametrize("key", ["delete", "administer", "READ", ""])
def test_unknown_operation_is_unknown(key: str) -> None:
    with pytest.raises(PermissionUnknown):
        parse_restrictions(payload([ALICE], [], **{key: payload([], [])["read"]}))


def test_missing_read_is_unknown() -> None:
    value = payload([], [])
    del value["read"]
    with pytest.raises(PermissionUnknown):
        parse_restrictions(value)


@pytest.mark.parametrize(
    "change",
    [
        {"_links": {"next": "/rest/api/content/100/restriction/byOperation/read?start=100"}},
        {"size": 100, "limit": 100},
        {"limit": 1},
        {"size": 5},
        {"size": None},
        {"limit": "100"},
        {"size": True},
        {"start": "0"},
        {"start": 25},
        {"start": True},
        {"start": None},
    ],
    ids=[
        "next link",
        "size equals limit",
        "size not below limit",
        "size differs",
        "no size",
        "limit text",
        "size bool",
        "start text",
        "start 25",
        "start bool",
        "start null",
    ],
)
@pytest.mark.parametrize("which", ["user", "group"])
def test_paged_listing_is_incomplete(change: dict[str, Any], which: str) -> None:
    value = payload([ALICE], [{"type": "group", "name": "dev"}])
    value["read"]["restrictions"][which].update(change)
    parsed = parse_restrictions(value)
    assert type(parsed) is Grants
    assert parsed.complete is False
    assert parsed.groups == ("dev",)


@pytest.mark.parametrize("which", ["user", "group"])
def test_listing_without_start_is_incomplete(which: str) -> None:
    value = payload([ALICE], [{"type": "group", "name": "dev"}])
    del value["read"]["restrictions"][which]["start"]
    parsed = parse_restrictions(value)
    assert type(parsed) is Grants
    assert parsed.complete is False


def test_paged_empty_listing_is_not_no_restriction() -> None:
    value = payload([], [])
    value["read"]["restrictions"]["user"]["_links"] = {"next": "/rest/api/next"}
    parsed = parse_restrictions(value)
    assert type(parsed) is Grants
    assert parsed.complete is False


def _malformed() -> list[Any]:
    base = payload([ALICE], [])
    found: list[Any] = [None, [], "read", 5]
    changes: list[tuple[tuple[str, ...], object]] = [
        (("read",), []),
        (("read",), None),
        (("read", "restrictions"), []),
        (("read", "restrictions", "user"), []),
        (("read", "restrictions", "user", "results"), {}),
        (("read", "restrictions", "user", "results"), None),
        (("read", "restrictions", "group", "results"), "x"),
        (("read", "restrictions", "user", "_links"), []),
        (("read", "operation"), "update"),
    ]
    for path, bad in changes:
        value = copy.deepcopy(base)
        target = value
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = bad
        found.append(value)
    for path in [
        ("read", "restrictions"),
        ("read", "restrictions", "user"),
        ("read", "restrictions", "group", "results"),
    ]:
        value = copy.deepcopy(base)
        target = value
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]
        found.append(value)
    entry = copy.deepcopy(base)
    entry["read"]["restrictions"]["user"]["results"] = ["alice"]
    found.append(entry)
    return found


@pytest.mark.parametrize("value", _malformed())
def test_malformed_shapes_are_unknown(value: Any) -> None:
    with pytest.raises(PermissionUnknown):
        parse_restrictions(value)


def test_with_user_states() -> None:
    parsed = parse_restrictions(payload([ALICE, {"type": "known", "userKey": "8a7f-0002"}], []))
    assert type(parsed) is Grants
    updated = with_user_states(parsed, [state("8a7f-0001", False)])
    assert type(updated) is Grants
    assert updated.users == (UserGrant("8a7f-0001", False), UserGrant("8a7f-0002", None))
    assert with_user_states(NO_RESTRICTION, []) is NO_RESTRICTION
    with pytest.raises(PermissionUnknown):
        with_user_states(parsed, {state("8a7f-0001", True)})  # type: ignore[arg-type]


def test_duplicate_state_raises() -> None:
    parsed = parse_restrictions(payload([ALICE], []))
    assert type(parsed) is Grants
    with pytest.raises(PermissionUnknown):
        with_user_states(parsed, [state("8a7f-0001", True), state("8a7f-0001", False)])
    with pytest.raises(PermissionUnknown):
        with_user_states(parsed, [state("8a7f-0009", True), state("8a7f-0009", True)])
