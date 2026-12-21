"""Oracle tests of the Jira mapping: soundness, exactness, narrowing (M06-5 criterion 6).

Synthetic: seeded random universes of invented users (``k<n>`` keys, ``n<n>`` usernames), groups,
roles and holders; host ``jira.example.test``. The true readers are computed by brute force from
Jira's semantics as the work file decides them: a user reads when active and a member of every
level; an anonymous visitor reads when every level holds ``anyone`` and the site setting is on.
Holders of the issue-context types grant nothing on a project item, unrecognised holders grant
nothing. The holders of an emitted principal are its own active user, the active members of its
group, the active users with its application, every active user for ``authenticated``, everyone
for ``public`` (the identity mapping's duty, see the work file's follow-ups).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from tests.connectors.jira.builders import (
    INSTANCE,
    actors,
    comment,
    grants,
    group_vis,
    issue,
    level,
    lookup,
    membership,
    project,
    request,
    role_vis,
    site,
    state,
)

from brain.connectors.jira import (
    NO_SECURITY,
    NO_VISIBILITY,
    NOBODY,
    AccessRequest,
    AccessResult,
    FieldValue,
    Grants,
    Holder,
    RoleRef,
    UserLookup,
    UserRef,
    map_access,
    with_users,
)
from brain.core.connector_api import PUBLIC, PermissionUnknown, Principal, check_namespaces

ANON = -1
APP = "app-k"
WORDS = ("sd.customer.portal.only", "reporterWithCreatePermission", "synthetic-word")
# Holders of a known type without the parameter they need: unrecognised as well.
BARE = (("group", None), ("group", ""), ("applicationRole", ""), ("projectRole", None))
FOREIGN = "99999"  # another project's id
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


@dataclass
class Universe:
    """One synthetic Jira installation and one item in it, with what the mapping is told."""

    rng: random.Random
    full: bool
    users: int = 0
    active: list[bool] = field(default_factory=list)
    has_app: list[bool] = field(default_factory=list)
    mode: list[str] = field(default_factory=list)  # key, name, lost (no lookup), keyless
    members: dict[str, set[int]] = field(default_factory=dict)
    roles: dict[str, tuple[set[int], set[str]]] = field(default_factory=dict)
    kind: str = "issue"
    lead: int = 0
    reporter: int | None = None
    assignee: int | None = None
    user_field: set[int] = field(default_factory=set)
    group_field: set[str] = field(default_factory=set)
    browse: list[tuple[str, str | None]] = field(default_factory=list)
    security: list[tuple[str, str | None]] | None = None
    visibility: tuple[str, str, bool] | None = None  # (group|role, name or id, by name)
    site_on: bool | None = False
    known_states: set[int] = field(default_factory=set)
    listed_groups: dict[str, bool] = field(default_factory=dict)  # group -> listing complete
    listed_roles: set[str] = field(default_factory=set)
    foreign: str | None = None  # a role whose actor listing is given for another project
    context_given: bool = True
    browse_complete: bool = True
    level_complete: bool = True
    hidden: tuple[tuple[str, str | None], ...] = ()  # holders an incomplete listing does not show


def build(seed: int, full: bool) -> Universe:
    rng = random.Random(seed)
    u = Universe(rng, full)
    u.users = rng.randint(1, 12)
    u.active = [rng.random() < 0.8 for _ in range(u.users)]
    u.has_app = [rng.random() < 0.4 for _ in range(u.users)]
    modes = ("key", "key", "name") if full else ("key", "key", "name", "lost", "keyless")
    u.mode = [rng.choice(modes) for _ in range(u.users)]
    people = range(u.users)
    for g in range(rng.randint(1, 6)):
        u.members[f"g{g}"] = {i for i in people if rng.random() < 0.4}
    for r in range(rng.randint(1, 4)):
        u.roles[f"R{r}"] = (
            {i for i in people if rng.random() < 0.3},
            {g for g in u.members if rng.random() < 0.3},
        )
    u.kind = rng.choice(("project", "issue", "comment"))
    u.lead = rng.randrange(u.users)
    u.reporter = rng.choice([None, *people])
    u.assignee = rng.choice([None, *people])
    u.user_field = {i for i in people if rng.random() < 0.3}
    u.group_field = {g for g in u.members if rng.random() < 0.3}
    u.browse = [holder(u) for _ in range(rng.randint(1, 5))]
    if u.kind != "project" and rng.random() < 0.5:
        u.security = [holder(u) for _ in range(rng.randint(1, 3))]
    if u.kind == "comment" and rng.random() < 0.5:
        if rng.random() < 0.5:
            u.visibility = ("group", rng.choice(sorted(u.members)), False)
        else:
            u.visibility = ("role", rng.choice(sorted(u.roles)), rng.random() < 0.5)
    u.site_on = rng.choice((True, False)) if full else rng.choice((True, False, None))

    def every() -> bool:
        return True if full else rng.random() < 0.7

    u.known_states = {i for i in people if every()}
    u.listed_groups = {g: (True if full else rng.random() < 0.8) for g in u.members if every()}
    u.listed_roles = {r for r in u.roles if every()}
    if not full and rng.random() < 0.05:
        u.foreign = rng.choice(sorted(u.roles))
        u.listed_roles.discard(u.foreign)
    u.context_given = every()
    u.browse_complete = True if full else rng.random() < 0.9
    u.level_complete = True if full else rng.random() < 0.9
    u.hidden = (u.browse[-1], *(u.security or [])[-1:])
    return u


def holder(u: Universe) -> tuple[str, str | None]:
    rng = u.rng
    kinds = [t for t in TYPES if not (u.full and t in ("app", "unrecognised"))]
    if u.full and u.kind == "project":
        kinds = [
            t
            for t in kinds
            if t not in ("reporter", "assignee", "userCustomField", "groupCustomField")
        ]
    kind = rng.choice(kinds)
    if kind == "group":
        return kind, rng.choice(sorted(u.members))
    if kind == "user":
        return kind, str(rng.randrange(u.users))
    if kind == "projectRole":
        return kind, rng.choice(sorted(u.roles))
    if kind == "unrecognised":
        return rng.choice([*((word, None) for word in WORDS), *BARE])
    if kind == "userCustomField":
        return kind, "customfield_1"
    if kind == "groupCustomField":
        return kind, "customfield_2"
    return kind, None


# --- truth -------------------------------------------------------------------------------------


def truth(u: Universe, kind: str, parameter: str | None) -> set[int]:
    everyone = set(range(u.users))
    context = u.kind != "project"
    if kind == "anyone":
        return everyone | {ANON}
    if kind == "authenticated":
        return everyone
    if kind == "app":
        return {i for i in everyone if u.has_app[i]}
    if kind == "applicationRole":  # with an empty parameter: unrecognised
        return set()
    if kind == "group" and parameter:
        return set(u.members[parameter])
    if kind == "user":
        return {int(str(parameter))}
    if kind == "projectRole" and parameter:
        users, groups = u.roles[str(parameter)]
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
    found = [set().union(*(truth(u, k, p) for k, p in u.browse))]
    if u.security is not None:
        found.append(set().union(*(truth(u, k, p) for k, p in u.security)))
    if u.visibility is not None:
        kind, name, _ = u.visibility
        found.append(truth(u, "group" if kind == "group" else "projectRole", name))
    return found


def readers(u: Universe) -> set[int]:
    within = set.intersection(*levels(u))
    found = {i for i in within if i != ANON and u.active[i]}
    if ANON in within and u.site_on is True:
        found.add(ANON)
    return found


def held_by(u: Universe, principal: Principal) -> set[int]:
    active = {i for i in range(u.users) if u.active[i]}
    if principal.value == PUBLIC:
        return active | {ANON}
    ident = principal.value.split(f"/{INSTANCE}", 1)[1].lstrip("/")
    if principal.kind == "authenticated":
        return active
    if principal.kind == "app":
        return {i for i in active if u.has_app[i]}
    if principal.kind == "group":
        return u.members[ident] & active
    assert principal.kind == "user"
    return {int(ident[1:])} & active


def holders_of(u: Universe, result: AccessResult) -> set[int]:
    return set().union(*(held_by(u, p) for p in result.evidence.principals))


# --- what the mapping is told -------------------------------------------------------------------


def user_ref(u: Universe, i: int) -> UserRef:
    mode = u.mode[i]
    if mode == "key":
        return UserRef("key", f"k{i}")
    if mode in ("name", "lost"):
        return UserRef("name", f"n{i}")
    return UserRef("key", None)


def resolved(u: Universe, i: int) -> UserRef:
    """A reference where no ``with_users`` call applies (lead, reporter, fields), as it would be."""
    ref = user_ref(u, i)
    found = with_users((Holder("user", None, ref),), lookups(u))[0].user
    assert found is not None
    return found


def lookups(u: Universe) -> list[UserLookup]:
    known = [i for i in range(u.users) if u.mode[i] == "name"]
    return [lookup(f"n{i}", f"k{i}", u.active[i] if i in u.known_states else None) for i in known]


def to_holder(u: Universe, kind: str, parameter: str | None) -> Holder:
    if kind == "authenticated":
        return Holder("applicationRole")
    if kind == "app":
        return Holder("applicationRole", APP)
    if kind == "user":
        return Holder("user", None, user_ref(u, int(str(parameter))))
    return Holder(kind, parameter)


def to_grants(u: Universe, pairs: list[tuple[str, str | None]], complete: bool) -> Grants:
    shown = pairs if complete else [pair for pair in pairs if pair not in u.hidden]
    holders = tuple(to_holder(u, k, p) for k, p in shown)
    return grants(*with_users(holders, lookups(u)), complete=complete)


def to_request(u: Universe) -> AccessRequest:
    names = [RoleRef(r, f"role {r}") for r in sorted(u.roles)]
    browse = project(
        grants_value=to_grants(u, u.browse, u.browse_complete),
        levels=["L1"],
        roles=names,
        lead_ref=resolved(u, u.lead),
    )
    roles = []
    for r in sorted(u.listed_roles):
        users, groups = u.roles[r]
        parsed = tuple(user_ref(u, i) for i in sorted(users))
        listing = actors(r, parsed, sorted(groups))
        roles.append(replace(listing, actors=with_users(listing.actors, lookups(u))))
    if u.foreign is not None:  # another project's actors for this role: everyone, every group
        everyone = tuple(user_ref(u, i) for i in range(u.users))
        roles.append(actors(u.foreign, everyone, sorted(u.members), project_id=FOREIGN))
    listings = []
    for g, complete in sorted(u.listed_groups.items()):
        keys = sorted(f"k{i}" for i in u.members[g])
        listings.append(membership(g, keys if complete else keys[:-1], complete=complete))
    states = [state(f"k{i}", u.active[i]) for i in sorted(u.known_states)]

    def person(i: int | None) -> object:
        return NOBODY if i is None else resolved(u, i)

    fields = [
        FieldValue("customfield_1", tuple(resolved(u, i) for i in sorted(u.user_field))),
        FieldValue("customfield_2", (), tuple(sorted(u.group_field))),
    ]
    the_issue = issue(
        NO_SECURITY if u.security is None else "L1",
        reporter_ref=person(u.reporter) if u.context_given else None,  # type: ignore[arg-type]
        assignee_ref=person(u.assignee) if u.context_given else None,  # type: ignore[arg-type]
        fields=fields if u.context_given else (),
    )
    visibility: object = NO_VISIBILITY
    if u.visibility is not None:
        kind, name, by_name = u.visibility
        visibility = (
            group_vis(name)
            if kind == "group"
            else role_vis(name=f"role {name}")
            if by_name
            else role_vis(name)
        )
    security = None
    if u.security is not None:
        security = replace(level("L1"), grants=to_grants(u, u.security, u.level_complete))
    return request(
        browse,
        kind=u.kind,
        issue_value=None if u.kind == "project" else the_issue,
        comment_value=comment(visibility) if u.kind == "comment" else None,  # type: ignore[arg-type]
        security_level=security,
        roles=roles,
        memberships=listings,
        user_states=states,
        site_value=site(u.site_on),
    )


# --- the tests ---------------------------------------------------------------------------------


def _cases(count: int, full: bool, offset: int) -> list[Universe]:
    return [build(seed, full) for seed in range(offset, offset + count)]


def outcome(u: Universe) -> AccessResult | None:
    """The mapping's result, or None when it raises (an incomplete listing showing nothing)."""
    try:
        return map_access(to_request(u))
    except PermissionUnknown:
        assert u.foreign is not None or not (u.browse_complete and u.level_complete)
        return None


def test_sound() -> None:
    raised = 0
    for u in _cases(2000, False, 0) + _cases(500, True, 50_000):
        result = outcome(u)
        if result is None:
            raised += 1
            continue
        assert holders_of(u, result) <= readers(u), u.rng
        if result.exact:  # an exact result is never narrower than the truth
            assert readers(u) <= holders_of(u, result)
        assert_shape(u, result)
    assert raised < 200


def assert_shape(u: Universe, result: AccessResult) -> None:
    """Decisions 4, 3 and 8 on one result: minimised, only active users, issue context absent."""
    values = {p.value for p in result.evidence.principals}
    if PUBLIC in values or f"jira:authenticated/{INSTANCE}" in values:
        assert len(values) == 1
    groups = {p.value.rsplit("/", 1)[1] for p in result.evidence.principals if p.kind == "group"}
    listed = set().union(*(u.members[g] for g in groups if u.listed_groups.get(g) is True))
    for principal in result.evidence.principals:
        if principal.kind == "user":
            index = int(principal.value.rsplit("/", 1)[1][1:])
            assert u.active[index]  # never a deactivated user
            assert index not in listed  # never a listed member of an emitted group
    context = ("reporter", "assignee", "userCustomField", "groupCustomField")
    shown = [pair for pair in u.browse if u.browse_complete or pair not in u.hidden]
    if u.kind == "project" and any(kind in context for kind, _ in shown):
        assert "issue_context_absent" in dict(result.reasons)


def test_exact_when_fully_known() -> None:
    for u in _cases(2000, True, 100_000):
        result = map_access(to_request(u))
        assert result.exact, result.reasons
        truly = readers(u)
        held = holders_of(u, result)
        assert truly == held
        assert (PUBLIC in {p.value for p in result.evidence.principals}) == (ANON in truly)


CHANGES: dict[str, Callable[[Universe], Universe | None]] = {}


def change(
    name: str,
) -> Callable[[Callable[[Universe], Universe | None]], Callable[[Universe], Universe | None]]:
    def register_change(
        fn: Callable[[Universe], Universe | None],
    ) -> Callable[[Universe], Universe | None]:
        CHANGES[name] = fn
        return fn

    return register_change


@change("remove a browse holder")
def _remove_browse(u: Universe) -> Universe | None:
    return replace(u, browse=u.browse[1:]) if len(u.browse) > 1 else None


@change("remove a level holder")
def _remove_level(u: Universe) -> Universe | None:
    return replace(u, security=u.security[1:]) if u.security and len(u.security) > 1 else None


@change("add a security level")
def _add_level(u: Universe) -> Universe | None:
    return replace(u, security=[holder(u)]) if u.kind != "project" and u.security is None else None


@change("add a visibility")
def _add_visibility(u: Universe) -> Universe | None:
    if u.kind != "comment" or u.visibility is not None:
        return None
    return replace(u, visibility=("group", sorted(u.members)[0], False))


@change("mark the browse listing incomplete")
def _incomplete(u: Universe) -> Universe | None:
    return replace(u, browse_complete=False) if len(u.browse) > 1 else None


@change("remove a membership listing")
def _no_membership(u: Universe) -> Universe | None:
    listed = dict(u.listed_groups)
    return replace(u, listed_groups=dict(list(listed.items())[1:])) if listed else None


@change("remove a role listing")
def _no_role(u: Universe) -> Universe | None:
    return replace(u, listed_roles=set(sorted(u.listed_roles)[1:])) if u.listed_roles else None


@change("site setting unknown")
def _site_unknown(u: Universe) -> Universe | None:
    return replace(u, site_on=None)


def test_changes_only_narrow() -> None:
    checked = 0
    for u in _cases(600, False, 200_000) + _cases(300, True, 300_000):
        before = outcome(u)
        if before is None:
            continue
        held = holders_of(u, before)
        old = {p.value for p in before.evidence.principals}
        variants = [fn(u) for fn in CHANGES.values()]
        for i in range(u.users):
            if u.active[i] and i in u.known_states:
                told = to_request(u)
                states = tuple(
                    state(s.key, s.active if s.key != f"k{i}" else False) for s in told.user_states
                )
                deactivated = map_access(replace(told, user_states=states))
                assert holders_of(u, deactivated) <= held
                break
        for variant in variants:
            if variant is None:
                continue
            after = outcome(variant)
            checked += 1
            if after is None:
                continue  # raising is narrower than any evidence
            assert holders_of(u, after) <= held, variant
            for principal in after.evidence.principals:
                # A principal may be new only when it stands for holders already reached: a group
                # no longer covered by `authenticated`, a user no longer covered by its group.
                assert principal.value in old or held_by(u, principal) <= held
    assert checked > 3000


def test_every_result_passes_check_namespaces() -> None:
    for u in _cases(1000, False, 400_000):
        result = outcome(u)
        if result is None:
            continue
        check_namespaces(result.evidence, frozenset({"jira"}))
        for principal in result.evidence.principals:
            assert principal.value == PUBLIC or principal.namespace == "jira"
            assert principal.value == PUBLIC or principal.kind in (
                "user",
                "group",
                "app",
                "authenticated",
            )
