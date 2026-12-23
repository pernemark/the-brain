"""Evidence through the contract, sound end to end (M06-2 criterion 12).

Synthetic: the seeded universes of M06-1's oracle (``test_access_oracle``: invented users ``k0``..,
groups ``g0``.., random levels, memberships and states) are served as a site under
``example.test`` through the replay transport, with a synthetic ``PermissionReads``. The true
reader set and the narrowing variants are the oracle's own.
"""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from brain.connectors.confluence import access_reads, map_access
from brain.connectors.confluence.access_model import AccessInput, Grants, UserGrant
from brain.connectors.confluence.access_policy import AccessResult
from brain.connectors.confluence.access_reads import SpaceGrants
from brain.core.connector_api import ItemRef, PermissionUnknown, check_namespaces
from brain.testing.connector_contract_evidence import check_evidence
from brain.testing.fake_fetch import Exchange

from .server import (
    JSON,
    NOW,
    RESTRICTION_EXPAND,
    FakeSite,
    Json,
    Reads,
    api,
    connector,
    group,
    page,
    serve,
    source,
    space_body,
    user,
)
from .test_access_oracle import Listing, Universe, _variants, universe

pytestmark = pytest.mark.anyio
SITES = 240
NAMESPACES = frozenset({"confluence"})


def _keys(world: Universe, people: set[int]) -> list[Json]:
    entries = []
    for person in sorted(people):
        key = world.keys[person]
        entry: dict[str, str] = {"type": "known", "username": f"CONF-CANARY-100-{person}"}
        if key is not None:
            entry["userKey"] = key
        entries.append(entry)
    return entries


def _rule(world: Universe, level: Listing | None) -> Json:
    def part(entries: list[Json], hidden: bool) -> Json:
        body: dict[str, Any] = {"results": entries, "start": 0, "limit": 200, "size": len(entries)}
        body["_links"] = {"next": "/CONF-CANARY-101"} if hidden else {}
        return body

    users: list[Json] = [] if level is None else _keys(world, level.users)
    groups: list[Json] = (
        [] if level is None else [{"type": "group", "name": f"g{g}"} for g in sorted(level.groups)]
    )
    hidden_users = level is not None and bool(level.hidden_users)
    hidden_groups = level is not None and bool(level.hidden_groups)
    return {
        "read": {
            "operation": "read",
            "restrictions": {
                "user": part(users, hidden_users),
                "group": part(groups, hidden_groups),
            },
        }
    }


def _members(world: Universe, name: str, keys: list[str], complete: bool) -> Exchange:
    entries: list[Json] = [{"type": "known", "userKey": key} for key in keys]
    if not complete:
        entries.append({"type": "known", "username": "CONF-CANARY-102"})
    body = {"results": entries, "start": 0, "limit": 200, "size": len(entries), "_links": {}}
    url = api("group", name, "member", query=[("start", "0"), ("limit", "200")])
    return Exchange("GET", url, 200, JSON, json.dumps(body).encode(), (), 100)


def served(world: Universe) -> tuple[FakeSite, list[Exchange], Reads, str]:
    """The site, its extra exchanges, the reads and the item id of ``world``."""
    pages: list[Json] = []
    rules: list[Exchange] = []
    for index, level in enumerate(world.chain):
        ident = str(1001 + index)
        pages.append(
            page(
                ident,
                "ALPHA",
                ancestors=[{k: p[k] for k in ("id", "type", "status", "title")} for p in pages],
            )
        )
        url = api(
            "content", ident, "restriction", "byOperation", query=[("expand", RESTRICTION_EXPAND)]
        )
        rules.append(
            Exchange("GET", url, 200, JSON, json.dumps(_rule(world, level)).encode(), (), 100)
        )
    for name in range(len(world.members)):
        listed, complete = world.membership_data.get(name, (set(), False))
        keys = [world.keys[p] for p in sorted(listed) if world.keys[p] is not None]
        whole = complete and all(world.keys[p] is not None for p in listed)
        rules.append(_members(world, f"g{name}", keys, whole))  # type: ignore[arg-type]
    space = world.space
    grants = Grants(
        tuple(UserGrant(world.keys[p], None) for p in sorted(space.users)),
        tuple(f"g{g}" for g in sorted(space.groups)),
        not space.hidden_users and not space.hidden_groups,
    )
    states = {
        world.keys[p]: world.active[p] for p in world.known_states if world.keys[p] is not None
    }
    reads = Reads(spaces={"ALPHA": SpaceGrants(grants, world.space_anonymous, NOW)}, active=states)  # type: ignore[arg-type]
    site = FakeSite(spaces={"ALPHA": space_body("ALPHA")}, contents=pages)
    return site, rules, reads, pages[-1]["id"]


def holders(world: Universe, principals: set[str]) -> set[int]:
    found: set[int] = set()
    for value in principals:
        matched = False
        for person, key in enumerate(world.keys):
            if key is not None and value == user(key):
                found.add(person)
                matched = True
        for name, people in enumerate(world.members):
            if value == group(f"g{name}"):
                found |= {p for p in people if world.active[p]}
                matched = True
        assert matched, "an emitted principal names nobody in the universe"
    return found


class Spy:
    def __init__(self) -> None:
        self.seen: list[tuple[AccessInput, AccessResult]] = []
        self.real = map_access

    def __call__(self, value: AccessInput) -> AccessResult:
        result = self.real(value)
        self.seen.append((value, result))
        return result


async def _run(world: Universe, spy: Spy | None = None) -> set[str] | None:
    site, extra, reads, ident = served(world)
    transport = serve(site, *extra)
    try:
        evidence = await connector(reads).permissions(
            source(transport, "ALPHA"), ItemRef(ident, "ALPHA/x")
        )
    except PermissionUnknown:
        return None
    check_namespaces(evidence, NAMESPACES)
    check_evidence(evidence, "item", NAMESPACES, None, denied=False)
    return {p.value for p in evidence.principals}


async def test_sound_and_equal_to_the_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = Spy()
    monkeypatch.setattr(access_reads, "map_access", spy)
    mapped = users = groups = 0
    for seed in range(SITES):
        world = universe(seed, full=seed % 2 == 0)
        before = len(spy.seen)
        principals = await _run(world)
        if principals is None:
            continue
        mapped += 1
        assert len(spy.seen) == before + 1
        given, result = spy.seen[-1]
        assert principals == {p.value for p in spy.real(given).evidence.principals}
        assert principals == {p.value for p in result.evidence.principals}
        assert holders(world, principals) <= world.readers(), seed
        users += sum(1 for p in principals if p.startswith("confluence:user/"))
        groups += sum(1 for p in principals if p.startswith("confluence:group/"))
    assert mapped >= 200
    assert users > 20
    assert groups > 20


def _empty(level: Listing) -> bool:
    return not (level.users or level.groups or level.hidden_users or level.hidden_groups)


async def test_changes_only_narrow_holders() -> None:
    """Removing a grant, adding a restriction, cutting a listing, removing a membership or
    deactivating a user never adds a holder."""
    rng = random.Random(11)
    checked = 0
    for seed in range(0, SITES, 3):
        world = universe(seed, full=seed % 2 == 0)
        before = await _run(world)
        if before is None:
            continue
        held = holders(world, before)
        for variant in _variants(world, rng):
            if any(_empty(level) for level in variant.levels()):
                # Confluence keeps no empty restriction: a restriction whose last entry is
                # removed is no restriction at all, which the oracle's empty level does not model.
                continue
            after = await _run(variant)
            if after is None:
                continue  # an unknown read hides the item: narrower than any evidence
            now_held = holders(variant, after)
            assert now_held <= variant.readers(), seed
            assert now_held <= held, seed
            checked += 1
    assert checked > 300
