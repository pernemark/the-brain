"""Oracle for the Confluence Cloud mapping: soundness, exactness and narrowing (M06-14 criterion
10).

Synthetic: seeded random sites of invented accounts (``u0``..), groups (``g0``..) and one space;
nothing is read from anywhere. Who may read is computed by brute force from the vendor's model as
the work file decides it: an account reads an item when it is active and, at the space level and at
every view restriction of the item and of everything above it, it is listed directly or is a member
of a listed group, or the level names all licensed users and it is no guest. A licence is what
every active ``atlassian`` account has that is no guest (the identity mapping's duty, decision 11).
Both systems for spaces, guests, apps and inactive accounts are among the sites.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace

from brain.connectors.confluencecloud import (
    NAMESPACE,
    AccessInput,
    AccessResult,
    Account,
    Holder,
    Listing,
    Node,
    RoleAssignment,
    Space,
    SpaceEntry,
    map_access,
)
from brain.core.connector_api import PermissionUnknown, check_namespaces
from tests.connectors.confluencecloud.builders import (
    EDITOR_ONLY,
    LICENSED,
    NOW,
    VIEWER,
    access,
    account,
    group_id,
    members,
    node,
    roles,
    user_id,
)

CASES = 2500
KINDS = ("page", "folder", "whiteboard", "database")


@dataclass
class Level:
    users: set[int]
    groups: set[int]
    licensed: bool = False
    hidden_users: set[int] = field(default_factory=set)  # left out of a cut listing
    hidden_groups: set[int] = field(default_factory=set)


@dataclass
class Person:
    active: bool
    app: bool
    guest: bool
    said_status: bool  # whether the source's answers say the status and type
    said_guest: bool


@dataclass
class World:
    people: list[Person]
    groups: list[set[int]]
    mode: str
    space: Level
    above: list[Level | None]
    above_kinds: list[str]
    page: Level | None
    data: dict[int, tuple[set[int], bool]]  # group -> (listed members, complete)
    noise: int  # seeds the entries that must count for nothing

    def levels(self) -> list[Level]:
        return [self.space, *(n for n in (*self.above, self.page) if n is not None)]

    def readers(self) -> set[int]:
        found = set()
        for number, person in enumerate(self.people):
            if person.active and all(
                number in level.users | level.hidden_users
                or any(number in self.groups[g] for g in level.groups | level.hidden_groups)
                or (level.licensed and not person.guest and not person.app)
                for level in self.levels()
            ):
                found.add(number)
        return found

    def holders(self, result: AccessResult) -> set[int]:
        found: set[int] = set()
        for value in result.evidence.principal_strings():
            matched = value == LICENSED
            if matched:
                found |= {
                    n for n, p in enumerate(self.people) if p.active and not p.guest and not p.app
                }
            for number, person in enumerate(self.people):
                if value == user_id(f"u{number}"):
                    matched = True
                    if person.active:
                        found.add(number)
            for group, people in enumerate(self.groups):
                if value == group_id(f"g{group}"):
                    matched = True
                    found |= {n for n in people if self.people[n].active}
            assert matched, "an emitted principal names nobody on the site"
        return found


def _listed(level: Level) -> list[Holder]:
    found = [Holder("user", f"u{n}") for n in sorted(level.users)]
    found += [Holder("group", f"g{n}") for n in sorted(level.groups)]
    if level.licensed:
        found.append(Holder("access_class", "all-licensed-users"))
    return found


def _complete(level: Level) -> bool:
    return not level.hidden_users and not level.hidden_groups


def _space(world: World) -> Space:
    rng = random.Random(world.noise)
    strangers = [Holder("group", f"g{rng.randrange(len(world.groups))}"), Holder("user", "u0")]
    if world.mode == "ROLES":
        assignments = [RoleAssignment(h, VIEWER) for h in _listed(world.space)]
        assignments += [RoleAssignment(h, EDITOR_ONLY) for h in strangers]
        assignments.append(RoleAssignment(strangers[0], "role-not-listed"))
        for word in ("anonymous-users", "authenticated-users", "all-product-admins"):
            assignments.append(RoleAssignment(Holder("access_class", word), VIEWER))
        rng.shuffle(assignments)
        return Space(
            "global",
            "current",
            "ROLES",
            NOW,
            assignments=Listing(assignments, _complete(world.space)),
            roles=roles(),
        )
    entries = [SpaceEntry(h, "read", "space") for h in _listed(world.space)]
    for holder in strangers:
        entries += [SpaceEntry(holder, "read", "page"), SpaceEntry(holder, "administer", "space")]
    entries.append(SpaceEntry(Holder("role", "r"), "read", "space"))
    rng.shuffle(entries)
    listing = Listing(entries, _complete(world.space))
    return Space("collaboration", "current", "PRE_ROLES", NOW, permissions=listing)


def _node(world: World, ident: str, kind: str, level: Level | None) -> Node:
    if level is not None:
        readers = Listing(_listed(level), _complete(level))
        return Node(ident, kind, "VIEW_RESTRICTED", NOW, readers)
    if random.Random(f"{world.noise}{ident}").random() < 0.3:
        # An edit restriction names people and changes nothing about viewing.
        return Node(ident, kind, "EDIT_RESTRICTED", NOW, Listing([Holder("user", "u0")], True))
    return node(ident, kind=kind)


def to_input(world: World) -> AccessInput:
    accounts: list[Account] = []
    for number, person in enumerate(world.people):
        status = ("active" if person.active else "inactive") if person.said_status else None
        kind = ("app" if person.app else "atlassian") if person.said_status else None
        guest = person.guest if person.said_guest else None
        # The user lookup says the status, a member list the guest flag.
        accounts.append(account(f"u{number}", status=status, kind=kind, guest=None))
        accounts.append(account(f"u{number}", status=None, kind=None, guest=guest))
    above = [
        _node(world, f"a{i}", kind, level)
        for i, (kind, level) in enumerate(zip(world.above_kinds, world.above, strict=True))
    ]
    return access(
        _node(world, "page", "page", world.page),
        above=above,
        space_value=_space(world),
        memberships=[
            members(f"g{g}", *(f"u{n}" for n in sorted(people)), complete=complete)
            for g, (people, complete) in sorted(world.data.items())
        ],
        accounts=accounts,
    )


def _subset(rng: random.Random, size: int, chance: float) -> set[int]:
    return {i for i in range(size) if rng.random() < chance}


def _level(rng: random.Random, people: int, groups: int, *, full: bool) -> Level:
    level = Level(_subset(rng, people, 0.3), _subset(rng, groups, 0.4))
    if rng.random() < 0.05:
        level = Level(set(), set())  # a restriction that names nobody
    if not full and rng.random() < 0.15 and len(level.users) + len(level.groups) > 1:
        if level.users and rng.random() < 0.5:
            level.hidden_users.add(level.users.pop())
        elif level.groups:
            level.hidden_groups.add(level.groups.pop())
    return level


def make_world(seed: int, *, full: bool) -> World:
    """A random site; ``full`` gives one where every fact the mapping needs is known."""
    rng = random.Random(seed)
    people = rng.randint(1, 12)
    groups = rng.randint(1, 6)
    persons = [
        Person(
            active=rng.random() < 0.8,
            app=rng.random() < 0.1,
            guest=rng.random() < 0.25,
            said_status=full or rng.random() < 0.8,
            said_guest=full or rng.random() < 0.7,
        )
        for _ in range(people)
    ]
    member_sets = [_subset(rng, people, 0.4) for _ in range(groups)]
    mode = rng.choice(["PRE_ROLES", "ROLES"])
    space = _level(rng, people, groups, full=full)
    space.licensed = mode == "ROLES" and rng.random() < 0.5
    depth = rng.randint(0, 3)
    above = [
        _level(rng, people, groups, full=full) if rng.random() < 0.35 else None
        for _ in range(depth)
    ]
    page = _level(rng, people, groups, full=full) if rng.random() < 0.35 else None
    data: dict[int, tuple[set[int], bool]] = {}
    for group in range(groups):
        if full or rng.random() < 0.6:
            listed = set(member_sets[group])
            complete = True
            if not full and listed and rng.random() < 0.15:
                listed.discard(min(listed))
                complete = False
            data[group] = (listed, complete)
    return World(
        people=persons,
        groups=member_sets,
        mode=mode,
        space=space,
        above=above,
        above_kinds=[rng.choice(KINDS) for _ in range(depth)],
        page=page,
        data=data,
        noise=seed,
    )


def _map(world: World) -> AccessResult | None:
    """None when the call raises: nobody is let in. Only a cut list that shows nothing may."""
    try:
        return map_access(to_input(world))
    except PermissionUnknown:
        assert any(
            not _complete(level) and not level.users and not level.groups and not level.licensed
            for level in world.levels()
        )
        return None


def test_sound() -> None:
    seen = {"licensed": 0, "guest": 0, "PRE_ROLES": 0, "ROLES": 0, "restricted": 0}
    for seed in range(CASES):
        for full in (False, True):
            world = make_world(seed, full=full)
            result = _map(world)
            if result is None:
                continue
            held = world.holders(result)
            assert held <= world.readers(), seed
            strings = result.evidence.principal_strings()
            assert "public" not in strings
            seen["licensed"] += LICENSED in strings
            seen["guest"] += any(world.people[n].guest for n in held)
            seen[world.mode] += bool(strings)
            seen["restricted"] += bool(strings) and len(world.levels()) > 1
    assert min(seen.values()) > 100, seen


def test_exact_when_fully_known() -> None:
    users = groups = 0
    for seed in range(CASES):
        world = make_world(seed, full=True)
        result = map_access(to_input(world))
        # An entry that names a role counts for nothing and marks the result: nothing else does.
        assert {reason for reason, _ in result.reasons} <= {"entry_unknown"}, seed
        held = world.holders(result)
        wanted = {n for n in world.readers() if not world.people[n].app}
        assert wanted <= held <= world.readers(), seed
        strings = result.evidence.principal_strings()
        users += sum(1 for s in strings if s.startswith(f"{NAMESPACE}:user/"))
        groups += sum(1 for s in strings if s.startswith(f"{NAMESPACE}:group/"))
    assert users > 100
    assert groups > 100


def _copy(level: Level) -> Level:
    return Level(
        set(level.users),
        set(level.groups),
        level.licensed,
        set(level.hidden_users),
        set(level.hidden_groups),
    )


def _clone(world: World) -> World:
    return replace(
        world,
        space=_copy(world.space),
        above=[None if n is None else _copy(n) for n in world.above],
        page=None if world.page is None else _copy(world.page),
    )


def _variants(world: World, rng: random.Random) -> list[World]:
    """Each takes one entry or one fact away, or adds one level."""
    found: list[World] = []
    for index in range(len(world.levels())):
        level = world.levels()[index]
        for person in sorted(level.users):
            other = _clone(world)
            other.levels()[index].users.discard(person)
            found.append(other)
            other = _clone(world)
            other.levels()[index].users.discard(person)
            other.levels()[index].hidden_users.add(person)
            found.append(other)
        for group in sorted(level.groups):
            other = _clone(world)
            other.levels()[index].groups.discard(group)
            found.append(other)
        if level.licensed:
            other = _clone(world)
            other.levels()[index].licensed = False
            found.append(other)
    added = _level(rng, len(world.people), len(world.groups), full=True)
    if world.page is None:
        found.append(replace(world, page=added))
    for index, current in enumerate(world.above):
        if current is None:
            above = list(world.above)
            above[index] = added
            found.append(replace(world, above=above))
    for group in sorted(world.data):
        data = dict(world.data)
        del data[group]
        found.append(replace(world, data=data))
        data = dict(world.data)
        data[group] = (world.data[group][0], False)
        found.append(replace(world, data=data))
    for number, who in enumerate(world.people):
        for change in (
            replace(who, active=False),
            replace(who, guest=True),
            replace(who, said_status=False),
            replace(who, said_guest=False),
        ):
            if change != who:
                people = list(world.people)
                people[number] = change
                found.append(replace(world, people=people))
    return found


def test_changes_only_narrow() -> None:
    rng = random.Random(5)
    checked = 0
    for seed in range(0, CASES, 4):
        world = make_world(seed, full=seed % 8 == 0)
        before = _map(world)
        if before is None:
            continue
        held = world.holders(before)
        for variant in _variants(world, rng):
            after = _map(variant)
            if after is None:
                continue
            now = variant.holders(after)
            assert now <= variant.readers(), seed
            assert now <= held, seed
            checked += 1
    assert checked > 5000


def test_every_result_passes_check_namespaces() -> None:
    for seed in range(CASES):
        for full in (False, True):
            result = _map(make_world(seed, full=full))
            if result is None:
                continue
            check_namespaces(result.evidence, frozenset({NAMESPACE}))
            for principal in result.evidence.principals:
                assert principal.kind in ("user", "group", "licensed")
