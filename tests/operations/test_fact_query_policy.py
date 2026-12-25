"""The queries of the fact routes and the refusals, pure (``docs/work/M13-20.md`` decisions 1 and
4). Each refusal over the route is in ``test_fact_refused.py``. No service."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from brain.operations import fact_query_policy as policy
from brain.operations.fact_query_policy import Refused, checked
from brain.operations.gap_page_calc import Place, shown

ID = "0b7e6a52-3f1c-4d2e-9a10-5c6d7e8f9a0b"
OTHER = "1b7e6a52-3f1c-4d2e-9a10-5c6d7e8f9a0b"


@pytest.mark.parametrize(
    ("route", "given", "found"),
    [
        (
            policy.GAPS,
            {},
            {
                **{"source": None, "only_gaps": False, "after": None, "limit": 100},
                "timeout_seconds": None,
            },
        ),
        (
            policy.GAPS,
            {
                **{"timeout_seconds": "120", "limit": "500", "after": f"{ID}.{OTHER}"},
                **{"only_gaps": "true", "source": ID},
            },
            {
                **{"source": UUID(ID), "only_gaps": True, "limit": 500, "timeout_seconds": 120},
                "after": Place(UUID(ID), UUID(OTHER)),
            },
        ),
        (
            policy.COLLECTIONS,
            {"source": ID, "limit": "1000", "after": ""},
            {"source": UUID(ID), "limit": 1000, "after": ""},
        ),
        (
            policy.COLLECTION,
            {"source": ID, "collection": " a/\n"},
            {"source": UUID(ID), "collection": " a/\n"},
        ),
        (policy.OPERATOR, {"name": "x"}, {"name": "x"}),
        (policy.DATABASE_ROLES, {}, {"prefix": "brain"}),
        (policy.DATABASE_ROLES, {"prefix": "x"}, {"prefix": "x"}),
        (
            policy.STALLS,
            {"after": ID, "limit": "1"},
            {"source": None, "after": UUID(ID), "limit": 1},
        ),
    ],
)
def test_a_query_that_is_allowed(route: str, given: dict[str, str], found: dict[str, Any]) -> None:
    assert checked(route, list(given.items())) == found


@pytest.mark.parametrize(
    "place",
    [Place(UUID(ID)), Place(UUID(ID), UUID(OTHER)), Place(UUID(ID), whole=True)],
    ids=["the items without one", "a collection", "a source without any"],
)
def test_the_place_that_a_page_gives_is_read_back(place: Place) -> None:
    assert checked(policy.GAPS, [("after", shown(place))])["after"] == place


@pytest.mark.parametrize("route", [policy.GAPS, policy.OPERATOR, policy.STALLS])
def test_what_is_no_query_is_refused_without_a_field(route: str) -> None:
    for pairs in (None, [("canary", "x")], [("name", "x"), ("canary", "x"), ("limit", "x")]):
        with pytest.raises(Refused) as raised:
            checked(route, pairs)
        assert (raised.value.code, raised.value.field) == ("invalid", None)


def test_a_refusal_holds_nothing_of_what_was_sent() -> None:
    for route, key, code in (
        (policy.GAPS, "source", "not_found"),
        (policy.GAPS, "after", "invalid"),
        (policy.STALLS, "limit", "invalid"),
        (policy.OPERATOR, "name", "invalid"),
    ):
        with pytest.raises(Refused) as raised:
            checked(route, [(key, "canary\0")])
        refused = raised.value
        assert (refused.code, refused.field) == (code, key)
        assert "canary" not in repr(refused) + str(refused) + str(refused.args)
        assert "canary" not in str(refused.answer())
        assert refused.__cause__ is None


@pytest.mark.parametrize(
    ("refused", "status", "message"),
    [
        (Refused("not_found", "source"), 404, "There is no such source."),
        (Refused("not_found", "collection"), 404, "There is no such collection."),
        (Refused("not_found", "name"), 404, "There is no such identity."),
        (Refused("invalid", "limit"), 422, "The query is not valid."),
        (
            Refused("busy"),
            409,
            "Another long read is running. Try again when it has ended.",
        ),
        (Refused("old_server"), 409, "The check needs PostgreSQL 16 or later."),
    ],
)
def test_the_body_of_each_refusal(refused: Refused, status: int, message: str) -> None:
    error = {"code": refused.code, "field": refused.field, "message": message}
    assert refused.answer() == (status, {"error": error})
