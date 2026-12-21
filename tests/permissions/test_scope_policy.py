"""Run scope against entitlement (M03-2 criterion 3, amendment M02-9 1): pure table tests.

The entitlement's sources are already enabled sources (the evaluator builds it), so a disabled
source and an id that never existed are both simply absent from it and must answer the same.
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from brain.core.principals import parse_principal
from brain.permissions.scope_policy import (
    EMPTY_ENTITLEMENT,
    EffectiveScope,
    Entitlement,
    InvalidScope,
    intersect,
)
from tests.permissions.support import service, user

A, B, C, D = uuid4(), uuid4(), uuid4(), uuid4()
NEVER_EXISTED = uuid4()
ALICE = user("alice", "github:team/x").principals
# A service whose stored set is {A, B, C}; B is disabled and C deleted, so its entitlement (built
# from the enabled sources by the evaluator) holds only A.
SERVICE = Entitlement(frozenset({A}), service("indexer").principals)
USER = Entitlement(frozenset({A, B, C}), ALICE)

TABLE: list[tuple[str, set[UUID] | None, Entitlement, frozenset[UUID], bool]] = [
    ("none gives the entitlement", None, USER, frozenset({A, B, C}), False),
    ("subset kept", {A, B}, USER, frozenset({A, B}), False),
    ("outside the entitlement dropped", {A, D}, USER, frozenset({A}), True),
    ("only outside", {D}, USER, frozenset(), True),
    ("never existed", {NEVER_EXISTED}, USER, frozenset(), True),
    ("empty request", set(), USER, frozenset(), False),
    ("empty entitlement, none", None, EMPTY_ENTITLEMENT, frozenset(), False),
    ("empty entitlement, request", {A}, EMPTY_ENTITLEMENT, frozenset(), True),
    ("service, none", None, SERVICE, frozenset({A}), False),
    ("service, disabled source", {B}, SERVICE, frozenset(), True),
    ("service, deleted source", {C}, SERVICE, frozenset(), True),
    ("service, never existed", {NEVER_EXISTED}, SERVICE, frozenset(), True),
    ("service, enabled and disabled", {A, B}, SERVICE, frozenset({A}), True),
]


@pytest.mark.parametrize(
    ("label", "requested", "entitlement", "sources", "narrowed"), TABLE, ids=[t[0] for t in TABLE]
)
def test_intersect_table(
    label: str,
    requested: set[UUID] | None,
    entitlement: Entitlement,
    sources: frozenset[UUID],
    narrowed: bool,
) -> None:
    del label
    result = intersect(requested, entitlement)
    assert result == EffectiveScope(sources, entitlement.principals, narrowed)


def test_never_widens() -> None:
    for _, requested, entitlement, _, _ in TABLE:
        result = intersect(requested, entitlement)
        assert result.sources <= entitlement.sources
        if requested is not None:
            assert result.sources <= requested
        assert result.principals == entitlement.principals


def test_disabled_and_never_existed_answer_identically() -> None:
    assert intersect({B}, SERVICE) == intersect({NEVER_EXISTED}, SERVICE)
    assert intersect({A, B}, SERVICE) == intersect({A, NEVER_EXISTED}, SERVICE)
    assert intersect({D}, USER) == intersect({NEVER_EXISTED}, USER)


def test_entitlement_without_principals_has_no_sources() -> None:
    assert Entitlement(frozenset({A}), frozenset()).sources == frozenset()
    assert EMPTY_ENTITLEMENT.sources == frozenset()
    assert EMPTY_ENTITLEMENT.principals == frozenset()


@pytest.mark.parametrize("requested", ["not-a-set", [A], {str(A)}, {A: 1}.keys() | {"x"}, A])
def test_malformed_run_scope_is_refused(requested: object) -> None:
    with pytest.raises(InvalidScope):
        intersect(requested, USER)  # type: ignore[arg-type]


def test_malformed_entitlement_is_refused() -> None:
    with pytest.raises(InvalidScope):
        intersect(None, object())  # type: ignore[arg-type]
    with pytest.raises(InvalidScope):
        Entitlement(frozenset({str(A)}), ALICE)  # type: ignore[arg-type]
    with pytest.raises(InvalidScope):
        Entitlement(frozenset({A}), frozenset({"github:team/x"}))  # type: ignore[arg-type]
    with pytest.raises(InvalidScope):
        EffectiveScope(frozenset({A}), ALICE, narrowed=1)  # type: ignore[arg-type]


def test_scopes_are_immutable_and_reprs_hide_ids() -> None:
    requested = {A, B}
    result = intersect(requested, USER)
    requested.add(C)
    assert result.sources == frozenset({A, B})
    assert str(A) not in repr(result)
    assert "team" not in repr(USER)
    assert parse_principal("github:team/x") in result.principals
