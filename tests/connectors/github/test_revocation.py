"""M05-1 criterion 8: revocation, determinism and freshness. Synthetic payloads only."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from tests.connectors.github.support import (
    HOST,
    ORG_ID,
    READ_AT,
    evaluate,
    from_raw,
    org_inputs,
    principals,
    raw_org,
    team,
    tree_entry,
    user,
)

from brain.connectors.github import Listing
from brain.core.connector_api import PUBLIC


def _remove_collaborator(raw: dict[str, Any]) -> None:
    raw["collaborators"] = [e for e in raw["collaborators"] if e["id"] != 7]


def _remove_team(raw: dict[str, Any]) -> None:
    raw["teams"] = [e for e in raw["teams"] if e["id"] != 10]


def _move_child(raw: dict[str, Any]) -> None:
    # Team 11 (a child of granted team 10) moves under team 15, which grants nothing.
    raw["team_tree"] = [e for e in raw["team_tree"] if e["id"] != 11] + [tree_entry(11, 15)]


def _pull_false(raw: dict[str, Any]) -> None:
    for entry in raw["collaborators"]:
        if entry["id"] == 7:
            entry["permissions"]["pull"] = False
            entry["role_name"] = "synthetic-no-access"


def _internal_to_private(raw: dict[str, Any]) -> None:
    raw["repository"]["visibility"] = "private"


def _public_to_private(raw: dict[str, Any]) -> None:
    raw["repository"]["visibility"] = "private"
    raw["repository"]["private"] = True


def _disable(raw: dict[str, Any]) -> None:
    raw["repository"]["disabled"] = True


ORG_MEMBERS = f"github:org-members/{HOST}/{ORG_ID}"
CHANGES: dict[str, tuple[str, Callable[[dict[str, Any]], None], str]] = {
    "collaborator-removed": ("private", _remove_collaborator, user(7)),
    "team-removed": ("private", _remove_team, team(10)),
    "child-moved": ("private", _move_child, team(11)),
    "pull-false": ("private", _pull_false, user(7)),
    "internal-to-private": ("internal", _internal_to_private, ORG_MEMBERS),
    "public-to-private": ("public", _public_to_private, PUBLIC),
    "disabled": ("private", _disable, user(7)),
}


@pytest.mark.parametrize(("visibility", "change", "revoked"), CHANGES.values(), ids=CHANGES.keys())
def test_revoked_between_reads(
    visibility: str, change: Callable[[dict[str, Any]], None], revoked: str
) -> None:
    raw = raw_org(visibility)
    first = evaluate(from_raw(raw))
    assert revoked in principals(first)
    change(raw)
    second = evaluate(from_raw(raw))
    assert revoked not in principals(second)
    if visibility != "public":
        assert PUBLIC not in principals(second)
    if change is _move_child:
        # Its own child moves with it; the rest of team 10's subtree keeps access.
        assert team(12) not in principals(second)
        assert team(10) in principals(second)


def _pages(entries: list[Any], rng: random.Random) -> Listing:
    shuffled = list(entries)
    rng.shuffle(shuffled)
    cuts = sorted(rng.sample(range(len(shuffled) + 1), rng.randint(0, 3)))
    pages = [shuffled[a:b] for a, b in zip([0, *cuts], [*cuts, len(shuffled)], strict=True)]
    joined = [entry for page in pages for entry in page]
    return Listing(tuple(joined) if rng.random() < 0.5 else joined, True)


def test_deterministic_and_order_free() -> None:
    rng = random.Random(518)
    for visibility in ("private", "internal"):
        expected = evaluate(org_inputs(visibility))
        assert evaluate(org_inputs(visibility)) == expected
        for _ in range(100):
            raw = raw_org(visibility)
            inputs = from_raw(raw)
            inputs["collaborators"] = _pages(raw["collaborators"], rng)
            inputs["teams"] = _pages(raw["teams"], rng)
            tree_listing = _pages(raw["team_tree"], rng)
            inputs["team_tree"] = type(inputs["team_tree"])(ORG_ID, tree_listing)
            evidence = evaluate(inputs)
            assert evidence == expected
            assert evidence.principals == expected.principals
    # No state between calls: a different repository in between changes nothing.
    first = evaluate(org_inputs())
    evaluate(org_inputs("public"))
    second = raw_org()
    _remove_collaborator(second)
    assert user(7) not in principals(evaluate(from_raw(second)))
    assert evaluate(org_inputs()) == first


@pytest.mark.parametrize(
    "read_at",
    [READ_AT, READ_AT.astimezone(timezone(timedelta(hours=-5))), datetime(2025, 1, 1, tzinfo=UTC)],
)
def test_read_at_from_argument_only(read_at: datetime) -> None:
    now = datetime.now(UTC)
    for shift in (timedelta(days=365), timedelta(days=-365)):
        raw = raw_org()
        stamp = (now + shift).strftime("%Y-%m-%dT%H:%M:%SZ")
        raw["repository"]["updated_at"] = stamp
        raw["repository"]["pushed_at"] = stamp
        for entry in raw["collaborators"]:
            entry["updated_at"] = stamp
        evidence = evaluate(from_raw(raw, read_at=read_at))
        assert evidence.read_at == read_at.astimezone(UTC)
        assert evidence.read_at.tzinfo is UTC
