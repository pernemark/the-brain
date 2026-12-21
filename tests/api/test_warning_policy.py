"""The D4 warning vocabulary and where each code applies (M10-2 criterion 1). Pure; synthetic."""

from __future__ import annotations

import itertools
from uuid import UUID

import pytest

from brain.api import run_identity
from brain.api import warning_policy as wp

OLD = UUID("00000000-0000-4000-8000-000000000001")
NEW = UUID("00000000-0000-4000-8000-000000000002")


class Str(str):
    pass


def test_vocabulary_and_order() -> None:
    assert wp.ORDER == ("stale", "inferred", "scope_incomplete", "permission_unverified")
    assert {"scope_incomplete", "permission_unverified"} == wp.RUN_WARNINGS
    assert {"stale", "inferred"} == wp.ITEM_WARNINGS
    assert set(wp.ORDER) == wp.RUN_WARNINGS | wp.ITEM_WARNINGS
    assert wp.SCOPE_INCOMPLETE == run_identity.SCOPE_INCOMPLETE


@pytest.mark.parametrize(
    ("held", "kind", "expected"),
    [
        ((), "user", ()),
        (("scope_incomplete",), "user", ("scope_incomplete",)),
        ((), "service", ("permission_unverified",)),
        (("scope_incomplete",), "service", ("scope_incomplete", "permission_unverified")),
        (("scope_incomplete", "scope_incomplete"), "user", ("scope_incomplete",)),
    ],
)
def test_run_warnings(held: tuple[str, ...], kind: str, expected: tuple[str, ...]) -> None:
    assert wp.run_warnings(held, kind) == expected


@pytest.mark.parametrize(
    ("held", "kind"),
    [
        (["scope_incomplete"], "user"),
        ((Str("scope_incomplete"),), "user"),
        (("stale",), "user"),
        (("partial",), "user"),
        (("permission_unverified",), "user"),
        (None, "user"),
        ((), True),
        ((), Str("user")),
        ((), "admin"),
        ((), None),
    ],
)
def test_run_warnings_refuses(held: object, kind: object) -> None:
    with pytest.raises(ValueError, match=r"^[a-z_ ]+$"):
        wp.run_warnings(held, kind)


def test_item_warnings_every_combination() -> None:
    for current, newer, inferred in itertools.product(
        [OLD, NEW, None], [False, True], [False, True]
    ):
        expected = tuple(
            code for code, on in (("stale", current != OLD or newer), ("inferred", inferred)) if on
        )
        got = wp.item_warnings(
            revision_id=OLD, current_revision_id=current, newer_at_source=newer, inferred=inferred
        )
        assert got == expected


@pytest.mark.parametrize(
    ("newer", "inferred"), [(1, False), (False, 1), (None, False), ("x", True)]
)
def test_item_warnings_refuses_flags(newer: object, inferred: object) -> None:
    with pytest.raises(ValueError, match="booleans"):
        wp.item_warnings(
            revision_id=OLD,
            current_revision_id=OLD,
            newer_at_source=newer,  # type: ignore[arg-type]
            inferred=inferred,  # type: ignore[arg-type]
        )
