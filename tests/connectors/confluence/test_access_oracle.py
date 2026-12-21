"""Oracle for the Confluence mapping: soundness, exactness and narrowing (M06-1 criteria 5, 10).

Synthetic: seeded random universes of invented users (``k0``..), groups (``g0``..) and one space
on ``wiki.example.org``; nothing is read from anywhere. The true reader set is computed by brute
force from Confluence's semantics as the work file decides them: a user reads an item when it is
active and, at the space level and at every view restriction of the item's chain, it is listed
directly or is a member of a listed group; anyone reads it when the site allows anonymous access,
the space grants view to anonymous and nothing on the chain is restricted.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace

from tests.connectors.confluence.builders import (
    access,
    group_id,
    membership,
    node,
    site,
    space,
    state,
    user_id,
)

from brain.connectors.confluence import (
    NAMESPACE,
    NO_RESTRICTION,
    AccessInput,
    AccessResult,
    Grants,
    UserGrant,
    map_access,
)
from brain.core.connector_api import PermissionUnknown, check_namespaces

CASES = 2000
EVERYONE = -1  # the holder that stands for any visitor, anonymous included


@dataclass
class Listing:
    users: set[int]
    groups: set[int]
    hidden_users: set[int] = field(default_factory=set)  # left out of an incomplete listing
    hidden_groups: set[int] = field(default_factory=set)


@dataclass
class Universe:
    keys: list[str | None]  # None: a user without a userKey
    active: list[bool]
    members: list[set[int]]
    space: Listing
    space_anonymous: bool
    site: bool | None
    chain: list[Listing | None]  # ancestors root first, then the item
    membership_data: dict[int, tuple[set[int], bool]]  # group -> (listed members, complete)
    known_states: set[int]
    grant_states: bool  # whether listings carry each user's active state

    def levels(self) -> list[Listing]:
        return [self.space, *(level for level in self.chain if level is not None)]

    def readers(self) -> set[int]:
        if self.site is True and self.space_anonymous and all(c is None for c in self.chain):
            return {EVERYONE, *range(len(self.keys))}
        found = set()
        for person in range(len(self.keys)):
            if self.active[person] and all(
                person in level.users | level.hidden_users
                or any(person in self.members[g] for g in level.groups | level.hidden_groups)
                for level in self.levels()
            ):
                found.add(person)
        return found

    def holders(self, result: AccessResult) -> set[int]:
        found: set[int] = set()
        for value in result.evidence.principal_strings():
            if value == "public":
                found |= {EVERYONE, *range(len(self.keys))}
                continue
            matched = False
            for person, key in enumerate(self.keys):
                if key is not None and value == user_id(key):
                    found.add(person)
                    matched = True
            for group, people in enumerate(self.members):
                if value == group_id(f"g{group}"):
                    found |= {p for p in people if self.active[p]}
                    matched = True
            assert matched, "an emitted principal names nobody in the universe"
        return found


def _grants(universe: Universe, listing: Listing) -> Grants:
    users = []
    for person in sorted(listing.users):
        state_value = universe.active[person] if universe.grant_states else None
        users.append(UserGrant(universe.keys[person], state_value))
    complete = not listing.hidden_users and not listing.hidden_groups
    return Grants(tuple(users), tuple(f"g{g}" for g in sorted(listing.groups)), complete)


def to_input(universe: Universe) -> AccessInput:
    nodes = [
        node(f"n{i}", NO_RESTRICTION if level is None else _grants(universe, level))
        for i, level in enumerate(universe.chain)
    ]
    keyed = [p for p in universe.known_states if universe.keys[p] is not None]
    return access(
        nodes[-1],
        ancestors=nodes[:-1],
        space_value=space(_grants(universe, universe.space), anonymous=universe.space_anonymous),
        site_value=site(universe.site),
        memberships=[
            membership(
                f"g{group}",
                [universe.keys[p] for p in sorted(people) if universe.keys[p] is not None],  # type: ignore[misc]
                complete=complete,
            )
            for group, (people, complete) in sorted(universe.membership_data.items())
        ],
        user_states=[state(universe.keys[p], universe.active[p]) for p in sorted(keyed)],  # type: ignore[arg-type]
    )


def _subset(rng: random.Random, size: int, chance: float) -> set[int]:
    return {i for i in range(size) if rng.random() < chance}


def _listing(rng: random.Random, people: int, groups: int, *, full: bool) -> Listing:
    listing = Listing(_subset(rng, people, 0.3), _subset(rng, groups, 0.4))
    if not listing.users and not listing.groups:
        listing.groups.add(rng.randrange(groups))
    if not full and rng.random() < 0.15 and len(listing.users | listing.groups) > 1:
        if listing.users and rng.random() < 0.5:
            listing.hidden_users.add(listing.users.pop())
        elif listing.groups:
            listing.hidden_groups.add(listing.groups.pop())
    return listing


def universe(seed: int, *, full: bool) -> Universe:
    """A random universe; ``full`` gives one where every fact the mapping needs is known."""
    rng = random.Random(seed)
    people = rng.randint(1, 12)
    groups = rng.randint(1, 6)
    keys: list[str | None] = [
        f"k{p}" if full or rng.random() > 0.1 else None for p in range(people)
    ]
    members = [_subset(rng, people, 0.4) for _ in range(groups)]
    chain = [
        _listing(rng, people, groups, full=full) if rng.random() < 0.5 else None
        for _ in range(rng.randint(0, 4) + 1)
    ]
    data: dict[int, tuple[set[int], bool]] = {}
    for group in range(groups):
        if full or rng.random() < 0.6:
            listed = set(members[group])
            complete = True
            if not full and listed and rng.random() < 0.15:
                listed.discard(min(listed))
                complete = False
            data[group] = (listed, complete)
    known = set(range(people)) if full else _subset(rng, people, 0.7)
    return Universe(
        keys=keys,
        active=[rng.random() < 0.8 for _ in range(people)],
        members=members,
        space=_listing(rng, people, groups, full=full),
        space_anonymous=rng.random() < 0.3,
        site=rng.choice([True, False]) if full else rng.choice([True, False, None]),
        chain=chain,
        membership_data=data,
        known_states=known,
        grant_states=full or rng.random() < 0.3,
    )


def _check_sound(world: Universe, result: AccessResult) -> set[int]:
    held = world.holders(result)
    assert held <= world.readers()
    return held


def test_sound() -> None:
    for seed in range(CASES):
        for full in (False, True):
            world = universe(seed, full=full)
            _check_sound(world, map_access(to_input(world)))


def test_exact_when_fully_known() -> None:
    emitted_users = emitted_groups = 0
    for seed in range(CASES):
        world = universe(seed, full=True)
        result = map_access(to_input(world))
        assert result.exact is True, (seed, result.reasons)
        assert world.holders(result) == world.readers()
        strings = result.evidence.principal_strings()
        emitted_users += sum(1 for s in strings if s.startswith("confluence:user/"))
        emitted_groups += sum(1 for s in strings if s.startswith("confluence:group/"))
    assert emitted_users > 100
    assert emitted_groups > 100


def _variants(world: Universe, rng: random.Random) -> list[Universe]:
    found: list[Universe] = []
    levels = [world.space, *(c for c in world.chain if c is not None)]
    level = rng.choice(levels)
    for person in sorted(level.users):
        found.append(_edited(world, level, users=level.users - {person}))
    for group in sorted(level.groups):
        found.append(_edited(world, level, groups=level.groups - {group}))
    for index, current in enumerate(world.chain):
        if current is None:
            chain = list(world.chain)
            # Groups only: a listed user would carry its state into the input, which is new
            # knowledge, not a narrowing change.
            added = _listing(rng, len(world.keys), len(world.members), full=True)
            chain[index] = Listing(set(), added.groups or {0})
            found.append(replace(world, chain=chain))
    if level.users or level.groups:
        hidden = _edited(world, level)
        target = hidden.space if level is world.space else None
        if target is None:
            target = hidden.chain[world.chain.index(level)]
        assert target is not None
        if target.users:
            person = min(target.users)
            target.users.discard(person)
            target.hidden_users.add(person)
        else:
            group = min(target.groups)
            target.groups.discard(group)
            target.hidden_groups.add(group)
        found.append(hidden)
    for group in sorted(world.membership_data):
        data = dict(world.membership_data)
        del data[group]
        found.append(replace(world, membership_data=data))
        people, _ = world.membership_data[group]
        data = dict(world.membership_data)
        data[group] = (people, False)
        found.append(replace(world, membership_data=data))
    for person in range(len(world.keys)):
        if world.active[person]:
            active = list(world.active)
            active[person] = False
            found.append(replace(world, active=active))
    return found


def _edited(world: Universe, level: Listing, **change: set[int]) -> Universe:
    def copy(listing: Listing) -> Listing:
        updated = Listing(
            set(listing.users),
            set(listing.groups),
            set(listing.hidden_users),
            set(listing.hidden_groups),
        )
        if listing is level:
            if "users" in change:
                updated.users = change["users"]
            if "groups" in change:
                updated.groups = change["groups"]
        return updated

    chain = [None if c is None else copy(c) for c in world.chain]
    return replace(world, space=copy(world.space), chain=chain)


def test_changes_only_narrow() -> None:
    rng = random.Random(5)
    checked = 0
    for seed in range(0, CASES, 4):
        world = universe(seed, full=seed % 8 == 0)
        before = map_access(to_input(world))
        held = world.holders(before)
        principals = set(before.evidence.principal_strings())
        for variant in _variants(world, rng):
            try:
                after = map_access(to_input(variant))
            except PermissionUnknown:
                continue  # an unknown level hides the item: narrower than any evidence
            now_held = _check_sound(variant, after)
            assert now_held <= held, seed
            checked += 1
            if "public" in principals:
                continue  # from public, any narrower evidence is narrowing
            for added in set(after.evidence.principal_strings()) - principals:
                # Only a user that an emitted group already covered can appear on its own.
                assert added.startswith("confluence:user/"), seed
    assert checked > 5000


def test_every_result_passes_check_namespaces() -> None:
    for seed in range(CASES):
        for full in (False, True):
            result = map_access(to_input(universe(seed, full=full)))
            check_namespaces(result.evidence, frozenset({NAMESPACE}))
            for principal in result.evidence.principals:
                assert principal.is_public or principal.kind in ("user", "group")
