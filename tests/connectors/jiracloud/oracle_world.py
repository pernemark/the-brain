"""Made-up Jira Cloud sites for the oracle test (M06-11 criterion 8).

Synthetic: seeded random accounts, groups, roles and holders; nothing is recorded from a site. A
:class:`Universe` is what the site *is*; :func:`readers` computes by brute force who may read its
item. :mod:`.oracle_told` writes what the mapping is told about it, in the documented shapes and,
in a partial universe, with parts missing.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

# (type, what it names): a group id, a user index, a role id, an application key or a field id.
Pair = tuple[str, str]

APP = "app-k"
# Ids that differ only in case are different ids, so a folded id reaches a stranger.
GROUP_IDS = ("0a-ab", "0a-aB", "0b-cd", "0b-cD", "0c-ef", "0c-eF")
# Names repeat and collide with ids, so a name read as an id reaches a stranger.
NAMES = ("Team", "team", "0a-ab", "0b-cd", "0c-eF")
TYPES = (
    "anyone",
    "authenticated",
    "app",
    "group",
    "user",
    "projectRole",
    "reporter",
    "assignee",
    "projectLead",
    "userCustomField",
    "groupCustomField",
    "unrecognised",
)
CONTEXT = ("reporter", "assignee", "userCustomField", "groupCustomField")
WORDS = ("sd.customer.portal.only", "reporterWithCreatePermission", "synthetic-word")


def account_id(index: int) -> str:
    return f"100000:{index // 2}-{'ab' if index % 2 == 0 else 'aB'}"


@dataclass
class Universe:
    """One synthetic site and one item in it."""

    rng: random.Random
    full: bool
    users: int = 0
    active: list[bool] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)  # atlassian, app, customer
    has_app: list[bool] = field(default_factory=list)
    members: dict[str, set[int]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)  # group id -> name
    roles: dict[str, tuple[set[int], set[str]]] = field(default_factory=dict)
    kind: str = "issue"
    lead: int = 0
    reporter: int | None = None
    assignee: int | None = None
    user_field: set[int] = field(default_factory=set)
    group_field: set[str] = field(default_factory=set)
    browse: list[Pair] = field(default_factory=list)
    security: list[Pair] | None = None
    visibility: tuple[str, str] | None = None  # (group|role, id)
    # What the mapping is told (all of it in a full universe).
    told_states: dict[int, str] = field(default_factory=dict)  # index -> full, partial or wrong
    lost_ids: set[int] = field(default_factory=set)  # references that carry "unknown"
    listed_groups: dict[str, bool] = field(default_factory=dict)  # group -> listing complete
    listed_roles: set[str] = field(default_factory=set)
    nameless: set[Pair] = field(default_factory=set)  # holders given with a parameter only
    visibility_id_given: bool = True
    context_given: bool = True
    browse_complete: bool = True
    level_complete: bool = True
    hidden: tuple[Pair, ...] = ()  # holders an incomplete browse listing does not show


def holder(u: Universe) -> Pair:
    rng = u.rng
    kinds = [t for t in TYPES if not (u.full and t in ("app", "unrecognised"))]
    if u.full and u.kind == "project":
        kinds = [t for t in kinds if t not in CONTEXT]
    kind = rng.choice(kinds)
    if kind == "group":
        return kind, rng.choice(sorted(u.members))
    if kind == "user":
        return kind, str(rng.randrange(u.users))
    if kind == "projectRole":
        return kind, rng.choice(sorted(u.roles))
    if kind == "unrecognised":
        return rng.choice(WORDS), ""
    if kind == "userCustomField":
        return kind, "customfield_1"
    if kind == "groupCustomField":
        return kind, "customfield_2"
    return kind, APP if kind == "app" else ""


def build(seed: int, full: bool) -> Universe:
    rng = random.Random(seed)
    u = Universe(rng, full)
    u.users = rng.randint(1, 12)
    people = range(u.users)
    u.active = [rng.random() < 0.8 for _ in people]
    u.kinds = [rng.choice(("atlassian",) * 6 + ("app", "customer")) for _ in people]
    u.has_app = [rng.random() < 0.4 for _ in people]
    for ident in rng.sample(GROUP_IDS, rng.randint(1, 6)):
        u.members[ident] = {i for i in people if rng.random() < 0.4}
        u.names[ident] = rng.choice(NAMES)
    for r in range(rng.randint(1, 4)):
        u.roles[str(10100 + r)] = (
            {i for i in people if rng.random() < 0.3},
            {g for g in sorted(u.members) if rng.random() < 0.3},
        )
    u.kind = rng.choice(("project", "issue", "comment"))
    u.lead = rng.randrange(u.users)
    u.reporter = rng.choice([None, *people])
    u.assignee = rng.choice([None, *people])
    u.user_field = {i for i in people if rng.random() < 0.3}
    u.group_field = {g for g in sorted(u.members) if rng.random() < 0.3}
    u.browse = [holder(u) for _ in range(rng.randint(1, 5))]
    if u.kind != "project" and rng.random() < 0.5:
        u.security = [holder(u) for _ in range(rng.randint(0, 3))]
    if u.kind == "comment" and rng.random() < 0.5:
        if rng.random() < 0.5:
            u.visibility = ("group", rng.choice(sorted(u.members)))
        else:
            u.visibility = ("role", rng.choice(sorted(u.roles)))

    def every() -> bool:
        return True if full else rng.random() < 0.75

    u.told_states = {i: "full" if every() else rng.choice(("partial", "none")) for i in people}
    u.lost_ids = set() if full else {i for i in people if rng.random() < 0.05}
    u.listed_groups = {g: every() for g in sorted(u.members) if every()}
    u.listed_roles = {r for r in sorted(u.roles) if every()}
    everywhere = [*u.browse, *(u.security or [])]
    u.nameless = set() if full else {p for p in everywhere if rng.random() < 0.08}
    u.visibility_id_given = every()
    u.context_given = every()
    u.browse_complete = True if full else rng.random() < 0.9
    u.level_complete = True if full else rng.random() < 0.95
    u.hidden = (u.browse[-1],)
    return u


# --- truth -------------------------------------------------------------------------------------


def with_access(u: Universe) -> set[int]:
    """The accounts that can sign in to Jira: active, and no customer of a service project."""
    return {i for i in range(u.users) if u.active[i] and u.kinds[i] != "customer"}


def truth(u: Universe, kind: str, what: str) -> set[int]:
    everyone = set(range(u.users))
    context = u.kind != "project"
    if kind in ("anyone", "authenticated"):
        return everyone
    if kind == "app":
        return {i for i in everyone if u.has_app[i]}
    if kind == "group":
        return set(u.members[what])
    if kind == "user":
        return {int(what)}
    if kind == "projectRole":
        users, groups = u.roles[what]
        return users.union(*(u.members[g] for g in groups))
    if kind == "projectLead":
        return {u.lead}
    if kind in ("reporter", "assignee") and context:
        person = u.reporter if kind == "reporter" else u.assignee
        return set() if person is None else {person}
    if kind == "userCustomField" and context:
        return set(u.user_field)
    if kind == "groupCustomField" and context:
        return set().union(*(u.members[g] for g in u.group_field))
    return set()


def levels(u: Universe) -> list[set[int]]:
    found = [set().union(*(truth(u, k, w) for k, w in u.browse))]
    if u.security is not None:
        found.append(set().union(*(truth(u, k, w) for k, w in u.security)))
    if u.visibility is not None:
        kind, ident = u.visibility
        found.append(truth(u, "group" if kind == "group" else "projectRole", ident))
    return found


def readers(u: Universe) -> set[int]:
    return set.intersection(with_access(u), *levels(u))
