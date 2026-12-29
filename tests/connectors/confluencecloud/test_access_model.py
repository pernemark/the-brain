"""Exact input (M06-14 criterion 2): every wrong value raises ``PermissionUnknown`` and nothing
else, with no exception chained to it. Synthetic: see ``builders``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

import pytest

from brain.connectors.confluencecloud import (
    AccessInput,
    Holder,
    Listing,
    Role,
    RoleAssignment,
    SpaceEntry,
    map_access,
)
from brain.core.connector_api import PermissionUnknown
from tests.connectors.confluencecloud.builders import (
    INSTANCE,
    NOW,
    VIEWER,
    access,
    account,
    members,
    node,
    space,
)

swap: Callable[..., Any] = replace  # the tests give wrong types on purpose


class Text(str):
    pass


class Many(list):  # type: ignore[type-arg]
    pass


class Zone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "Z"


class Deleted:
    """An object whose attributes raise."""

    def __getattr__(self, name: str) -> object:
        raise RuntimeError("canary")


NAIVE = datetime(2026, 1, 1)
FUTURE = datetime.now(UTC) + timedelta(days=2)
ROLES_SPACE = space(("u1",), mode="ROLES")


def _cases() -> list[tuple[str, object]]:
    good = access(
        node("p", users=("u1",)),
        space_value=space(("u1",), ("g1",)),
        above=[node("a")],
        memberships=[members("g1", "u1")],
        accounts=[account("u1")],
    )
    cases: list[tuple[str, object]] = [
        ("not an input", object()),
        ("none", None),
        ("instance with a slash", swap(good, instance="a/b")),
        ("instance empty", swap(good, instance="")),
        ("instance subclass", swap(good, instance=Text(INSTANCE))),
        ("no space", swap(good, space=None)),
        ("no content", swap(good, content=None)),
        ("no status", swap(good, content_status=None)),
        ("status subclass", swap(good, content_status=Text("current"))),
        ("attachment status int", swap(good, attachment_status=1)),
        ("ancestors a set", swap(good, ancestors={node("a")})),
        ("ancestors a list subclass", swap(good, ancestors=Many())),
        ("ancestors none", swap(good, ancestors=None)),
        ("reaches top not a bool", swap(good, reaches_top=1)),
        ("list cut before the top", swap(good, reaches_top=False)),
        ("memberships none", swap(good, memberships=None)),
        ("accounts none", swap(good, accounts=None)),
        ("embed above", swap(good, ancestors=[node("a", kind="embed")])),
        ("unknown type above", swap(good, ancestors=[node("a", kind="slide")])),
        ("blog post above", swap(good, ancestors=[node("a", kind="blogpost")])),
        ("loop", swap(good, ancestors=[node("a"), node("b"), node("a")])),
        ("item above itself", swap(good, ancestors=[node("p")])),
        ("content a folder", swap(good, content=node("p", kind="folder"))),
        ("blog post with ancestors", swap(good, content=node("p", kind="blogpost"))),
        ("too many above", swap(good, ancestors=[node(f"a{i}") for i in range(1001)])),
        ("node id int", swap(good, content=swap(node("p"), id=1))),
        ("node state bool", swap(good, content=swap(node("p"), state=True))),
        ("readers a list", swap(good, content=swap(node("p", users=()), readers=[]))),
        (
            "readers complete not a bool",
            swap(good, content=swap(node("p"), readers=Listing([], 1))),  # type: ignore[arg-type]
        ),
        (
            "holder id int",
            swap(good, content=swap(node("p"), readers=Listing([Holder("user", 1)], True))),  # type: ignore[arg-type]
        ),
        ("space mode subclass", swap(good, space=swap(good.space, mode=Text("PRE_ROLES")))),
        ("space type none", swap(good, space=swap(good.space, type=None))),
        (
            "space entry target none",
            swap(
                good,
                space=swap(
                    good.space,
                    permissions=Listing([SpaceEntry(Holder("user", "u1"), "read", None)], True),  # type: ignore[arg-type]
                ),
            ),
        ),
        (
            "assignment role none",
            swap(
                good,
                space=swap(
                    ROLES_SPACE,
                    assignments=Listing([RoleAssignment(Holder("user", "u1"), None)], True),  # type: ignore[arg-type]
                ),
            ),
        ),
        (
            "role permissions a string",
            swap(
                good,
                space=swap(ROLES_SPACE, roles=Listing([Role(VIEWER, "read/space")], True)),
            ),
        ),
        ("membership twice", swap(good, memberships=[members("g1"), members("g1")])),
        ("member id int", swap(good, memberships=[members("g1", 1)])),  # type: ignore[arg-type]
        ("account guest int", swap(good, accounts=[account("u1", guest=0)])),  # type: ignore[arg-type]
        ("account status int", swap(good, accounts=[account("u1", status=1)])),  # type: ignore[arg-type]
        ("unreadable", swap(good, space=Deleted())),
        ("time missing", swap(good, content=swap(node("p"), read_at=None))),
    ]
    for label, moment in (
        ("naive", NAIVE),
        ("future", FUTURE),
        ("foreign zone", NOW.replace(tzinfo=Zone())),
        ("text", "2026-01-01T00:00:00Z"),
    ):
        cases += [
            (f"space {label}", swap(good, space=swap(good.space, read_at=moment))),
            (f"node {label}", swap(good, content=swap(node("p"), read_at=moment))),
            (f"members {label}", swap(good, memberships=[members("g1", read_at=moment)])),  # type: ignore[arg-type]
            (f"account {label}", swap(good, accounts=[account("u1", read_at=moment)])),  # type: ignore[arg-type]
        ]
    return cases


CASES = _cases()


@pytest.mark.parametrize(("label", "value"), CASES, ids=[label for label, _ in CASES])
def test_malformed_input_is_unknown(label: str, value: object) -> None:
    with pytest.raises(PermissionUnknown) as caught:
        map_access(value)  # type: ignore[arg-type]
    assert type(caught.value) is PermissionUnknown, label
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "canary" not in str(caught.value)


def test_keywords_that_would_widen_are_required() -> None:
    for omitted in ("content_status", "ancestors", "reaches_top"):
        given = {"content_status": "current", "ancestors": (), "reaches_top": True}
        del given[omitted]
        with pytest.raises(TypeError):
            AccessInput(INSTANCE, space(), node("p"), **given)  # type: ignore[arg-type]


def test_repr_shows_no_values() -> None:
    value = access(
        node("secret-node", users=("secret-user",)),
        space_value=space(("secret-user",), ("secret-group",)),
        memberships=[members("secret-group", "secret-user")],
        accounts=[account("secret-user")],
    )
    parts = [value, value.space, value.content, value.memberships, value.accounts]
    result = map_access(value)
    text = repr(parts) + repr(result) + repr(value.content.readers)
    assert "secret-" not in text.replace(INSTANCE, "")
