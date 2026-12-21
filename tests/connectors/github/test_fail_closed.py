"""M05-1 criterion 7: every failure is ``PermissionUnknown``; only ``github`` principals.

The fuzz compares the mapping with an independent oracle written here from the work file's
decisions (a different algorithm: the tree is walked upwards from every team). Seeded
``random.Random`` only; synthetic payloads only.
"""

from __future__ import annotations

import copy
import random
import re
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from tests.connectors.github.hostile import HOSTILE, Case
from tests.connectors.github.support import (
    ORG_ID,
    ORG_REPO_ID,
    collaborator,
    evaluate,
    from_raw,
    listing,
    org_inputs,
    principals,
    raw_org,
    repo_team,
    tree,
    tree_entry,
    user_inputs,
)
from tests.connectors.github.support import READ_AT as GIVEN_READ_AT

from brain.connectors.github import MAX_PRINCIPALS, MESSAGES, NAMESPACE, TeamTree
from brain.connectors.github.unknown_policy import READ_AT, TOO_MANY
from brain.core.connector_api import PUBLIC, PermissionUnknown, check_namespaces

BUILTIN = frozenset({"read", "triage", "write", "maintain", "admin", "pull", "push"})
MAX_ID = 2**63 - 1
HOSTS = ("github.com", "code.example.test", "xn--bcher-kva.example.test", "a-1.b.example.test")


def unknown(inputs: dict[str, Any]) -> str:
    with pytest.raises(PermissionUnknown) as raised:
        evaluate(inputs)
    assert type(raised.value) is PermissionUnknown
    assert str(raised.value) in MESSAGES
    return str(raised.value)


@pytest.mark.parametrize("case", HOSTILE.values(), ids=HOSTILE.keys())
def test_hostile_payloads(case: Case) -> None:
    assert len(HOSTILE) >= 40
    unknown(case())


# --- the oracle ------------------------------------------------------------------------------


class Unknown(Exception):
    pass


def _id(value: Any) -> int:
    if type(value) is not int or not 0 < value <= MAX_ID:
        raise Unknown
    return value


def _obj(value: Any) -> dict[str, Any]:
    if type(value) is not dict:
        raise Unknown
    return value


def _entries(value: Any) -> list[Any]:
    if type(value) is not list or len(value) > 100_000:
        raise Unknown
    return value


def _reads(entry: dict[str, Any], role_key: str) -> bool:
    role = entry.get(role_key) if role_key in entry else None
    if role_key in entry and type(role) is not str:
        raise Unknown
    if "permissions" in entry:
        pull = _obj(entry["permissions"]).get("pull", None)
        if type(pull) is not bool or (role in BUILTIN and pull is False):
            raise Unknown
        return pull
    if role not in BUILTIN:
        raise Unknown
    return True


def _answers(entries: list[Any], role_key: str, kinds: bool) -> dict[int, tuple[bool, bool]]:
    found: dict[int, tuple[bool, bool]] = {}
    for raw_entry in entries:
        entry = _obj(raw_entry)
        key = _id(entry.get("id"))
        is_user = True
        if kinds:
            kind = entry.get("type")
            if type(kind) is not str or kind not in ("User", "Bot"):
                raise Unknown
            is_user = kind == "User"
        answer = (is_user, _reads(entry, role_key))
        if found.setdefault(key, answer) != answer:
            raise Unknown
    return found


def _ancestors_granted(team: int, parents: dict[int, int | None], granted: set[int]) -> bool:
    current: int | None = team
    for _ in range(len(parents) + 1):
        if current is None:
            return False
        if current in granted:
            return True
        current = parents[current]
    raise Unknown  # more steps than teams: a cycle


def oracle(
    raw: dict[str, Any], host: str, anonymous: bool, repository_id: int, tree_org: int
) -> set[str] | None:
    """The principals the work file's decisions give, or None for unknown."""
    try:
        return _oracle(raw, host, anonymous, repository_id, tree_org)
    except Unknown:
        return None


def _oracle(
    raw: dict[str, Any], host: str, anonymous: bool, repository_id: int, tree_org: int
) -> set[str]:
    repo = _obj(raw["repository"])
    if _id(repo.get("id")) != repository_id:
        raise Unknown
    private, disabled = repo.get("private"), repo.get("disabled")
    if type(private) is not bool or type(disabled) is not bool:
        raise Unknown
    owner = _obj(repo.get("owner"))
    owner_id = _id(owner.get("id"))
    if owner.get("type") not in ("User", "Organization") or type(owner.get("type")) is not str:
        raise Unknown
    by_user = owner["type"] == "User"
    visibility = repo.get("visibility", "private" if private else "public")
    if type(visibility) is not str or visibility not in ("public", "private", "internal"):
        raise Unknown
    if (visibility == "public") == private or (visibility == "internal" and by_user):
        raise Unknown
    if disabled:
        return set()
    if visibility == "public":
        return {PUBLIC} if anonymous else {f"github:instance-users/{host}"}
    if raw["collaborators"] is None:
        raise Unknown
    users = _answers(_entries(raw["collaborators"]), "role_name", kinds=True)
    result = {f"github:user/{host}/{key}" for key, answer in users.items() if answer == (1, 1)}
    if by_user:
        if raw["team_tree"] is not None or (raw["teams"] is not None and _entries(raw["teams"])):
            raise Unknown
        result.add(f"github:user/{host}/{owner_id}")
    else:
        if raw["teams"] is None:
            raise Unknown
        teams = _answers(_entries(raw["teams"]), "permission", kinds=False)
        reading = {key for key, (_, read) in teams.items() if read}
        if raw["team_tree"] is not None:
            if tree_org != owner_id:
                raise Unknown
            parents: dict[int, int | None] = {}
            for raw_entry in _entries(raw["team_tree"]):
                entry = _obj(raw_entry)
                if "parent" not in entry:
                    raise Unknown
                parent = None if entry["parent"] is None else _id(_obj(entry["parent"]).get("id"))
                if parents.setdefault(_id(entry.get("id")), parent) != parent:
                    raise Unknown
            if any(p is not None and p not in parents for p in parents.values()):
                raise Unknown
            if any(key not in parents for key in teams):
                raise Unknown
            for key in parents:
                if _ancestors_granted(key, parents, reading):
                    result.add(f"github:team/{host}/{key}")
        elif reading:
            raise Unknown
        if visibility == "internal":
            result.add(f"github:org-members/{host}/{owner_id}")
    if len(result) > MAX_PRINCIPALS:
        raise Unknown
    return result


# --- the fuzz --------------------------------------------------------------------------------

POOL: list[Any] = [
    None,
    True,
    False,
    0,
    -1,
    1,
    7,
    10,
    500,
    MAX_ID + 1,
    1.0,
    "7",
    "public",
    "User",
    "Bot",
    "Organization",
    "read",
    "Admin",
    "push",
    "private",
    "internal",
    {},
    [],
    {"id": 7},
    {"id": 10},
    {"pull": True},
    {"pull": False},
    "1/../confluence:group/x",
]


def paths(value: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    found = [prefix] if prefix else []
    if type(value) is dict:
        for key, item in value.items():
            found += paths(item, (*prefix, key))
    elif type(value) is list:
        for index, item in enumerate(value):
            found += paths(item, (*prefix, index))
    return found


def corrupt(raw: dict[str, Any], rng: random.Random) -> None:
    targets = paths(raw)
    path = rng.choice(targets)
    holder: Any = raw
    for key in path[:-1]:
        holder = holder[key]
    last = path[-1]
    operation = rng.randrange(4)
    if operation == 0 and len(path) > 1:
        del holder[last]
    elif operation == 1 and type(holder) is list:
        holder.append(copy.deepcopy(rng.choice(holder)))
    elif operation == 2 and len(path) == 1:
        holder[last] = None
    else:
        holder[last] = copy.deepcopy(rng.choice(POOL))


def check(
    raw: dict[str, Any], host: str, anonymous: bool, repository_id: int, tree_org: int = ORG_ID
) -> set[str] | None:
    expected = oracle(raw, host, anonymous, repository_id, tree_org)
    repo = raw["repository"]
    if expected is not None and PUBLIC in expected:
        assert type(repo) is dict  # never public otherwise
        assert repo.get("private") is False
    inputs = from_raw(
        copy.deepcopy(raw), host=host, anonymous_public=anonymous, repository_id=repository_id
    )
    if inputs["team_tree"] is not None:
        inputs["team_tree"] = TeamTree(tree_org, inputs["team_tree"].listing)
    if expected is None:
        unknown(inputs)
    else:
        assert principals(evaluate(inputs)) == expected
    return expected


def base(rng: random.Random) -> tuple[dict[str, Any], int]:
    if rng.random() < 0.2:
        inputs = user_inputs()
        raw = {
            "repository": inputs["repository"],
            "collaborators": [collaborator(7), collaborator(40, kind="Bot")],
            "teams": None if rng.random() < 0.5 else [],
            "team_tree": None,
        }
        return raw, inputs["repository_id"]
    return raw_org(rng.choice(["private", "private", "internal", "public"])), ORG_REPO_ID


def test_every_error_path_is_unknown() -> None:
    rng = random.Random(51)
    outcomes = {"unknown": 0, "evidence": 0}
    for _ in range(2_000):
        raw, repository_id = base(rng)
        for _ in range(rng.randint(1, 3)):
            corrupt(raw, rng)
        result = check(raw, rng.choice(HOSTS), rng.random() < 0.5, repository_id)
        outcomes["unknown" if result is None else "evidence"] += 1
    assert outcomes["unknown"] > 500
    assert outcomes["evidence"] > 100


# --- read_at ---------------------------------------------------------------------------------


class OtherTz(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "other"


class DatetimeSubclass(datetime):
    pass


READ_ATS: dict[str, Any] = {
    "naive": datetime(2026, 6, 1, 12, 0),
    "subclass": DatetimeSubclass(2026, 6, 1, 12, 0, tzinfo=UTC),
    "foreign-tzinfo": datetime(2026, 6, 1, 12, 0, tzinfo=OtherTz()),
    "future": datetime.now(UTC) + timedelta(days=365),
    "date": datetime(2026, 6, 1, tzinfo=UTC).date(),
    "string": "2026-06-01T12:00:00Z",
    "timestamp": 1_780_000_000,
    "none": None,
}


@pytest.mark.parametrize("read_at", READ_ATS.values(), ids=READ_ATS.keys())
@pytest.mark.parametrize("visibility", ["public", "private", "internal", "disabled"])
def test_read_at_refused(read_at: Any, visibility: str) -> None:
    inputs = org_inputs("private" if visibility == "disabled" else visibility)
    inputs["repository"]["disabled"] = visibility == "disabled"
    assert unknown(inputs | {"read_at": read_at}) == READ_AT


def test_read_at_accepted_forms() -> None:
    for read_at in (
        GIVEN_READ_AT,
        GIVEN_READ_AT.astimezone(timezone(timedelta(hours=2))),
        GIVEN_READ_AT.astimezone(ZoneInfo("Europe/Stockholm")),
    ):
        evidence = evaluate(org_inputs() | {"read_at": read_at})
        assert evidence.read_at == GIVEN_READ_AT
        assert evidence.read_at.tzinfo is UTC


# --- namespace and bound ---------------------------------------------------------------------


def generated(rng: random.Random) -> tuple[dict[str, Any], int]:
    by_user = rng.random() < 0.25
    owner_id = rng.choice([9, 500, rng.randint(1, MAX_ID)])
    visibility = rng.choice(["public", "private"] if by_user else ["public", "private", "internal"])
    repository_id = rng.randint(1, MAX_ID)
    repo = {
        "id": repository_id,
        "name": "synthetic-generated",
        "private": visibility != "public",
        "visibility": visibility,
        "disabled": rng.random() < 0.05,
        "archived": rng.random() < 0.2,
        "fork": rng.random() < 0.2,
        "owner": {"id": owner_id, "type": "User" if by_user else "Organization"},
    }
    if rng.random() < 0.2:
        del repo["visibility"]
    roles = ["read", "triage", "write", "maintain", "admin", "pull", "push", "custom"]
    collaborators = []
    for _ in range(rng.randint(0, 20)):
        role = rng.choice(roles)
        pull = role != "custom" or rng.random() < 0.5
        collaborators.append(
            collaborator(
                rng.randint(1, 10**6),
                role=role,
                pull=pull if (role == "custom" or rng.random() < 0.5) else None,
                kind="Bot" if rng.random() < 0.1 else "User",
            )
        )
    team_ids = rng.sample(range(1, 10**6), rng.randint(0, 15))
    forest = [
        tree_entry(t, rng.choice(team_ids[:i]) if i and rng.random() < 0.7 else None)
        for i, t in enumerate(team_ids)
    ]
    teams = [
        repo_team(t, role="custom", pull=rng.random() < 0.6)
        for t in rng.sample(team_ids, min(len(team_ids), rng.randint(0, 4)))
    ]
    raw = {
        "repository": repo,
        "collaborators": collaborators,
        "teams": None if by_user else teams,
        "team_tree": None if by_user else forest,
    }
    return raw, repository_id


PATTERNS = [
    re.compile(r"github:user/(?P<host>[a-z0-9.-]+)/[1-9][0-9]*"),
    re.compile(r"github:team/(?P<host>[a-z0-9.-]+)/[1-9][0-9]*"),
    re.compile(r"github:org-members/(?P<host>[a-z0-9.-]+)/[1-9][0-9]*"),
    re.compile(r"github:instance-users/(?P<host>[a-z0-9.-]+)"),
]


def test_namespace_only_github() -> None:
    rng = random.Random(5101)
    kinds: set[str] = set()
    for _ in range(500):
        raw, repository_id = generated(rng)
        host = rng.choice(HOSTS)
        anonymous = rng.random() < 0.5
        owner_id = raw["repository"]["owner"]["id"]
        expected = check(raw, host, anonymous, repository_id, owner_id)
        assert expected is not None
        inputs = from_raw(raw, host=host, anonymous_public=anonymous, repository_id=repository_id)
        if inputs["team_tree"] is not None:
            inputs["team_tree"] = TeamTree(owner_id, inputs["team_tree"].listing)
        evidence = evaluate(inputs)
        check_namespaces(evidence, frozenset({NAMESPACE}))
        for value in evidence.principal_strings():
            if value == PUBLIC:
                kinds.add(PUBLIC)
                continue
            matches = [p.fullmatch(value) for p in PATTERNS]
            found = [m for m in matches if m is not None]
            assert len(found) == 1, value
            assert found[0].group("host") == host
            kinds.add(value.split("/")[0])
    assert kinds == {
        PUBLIC,
        "github:user",
        "github:team",
        "github:org-members",
        "github:instance-users",
    }


def test_principal_bound() -> None:
    many = [collaborator(i) for i in range(1, MAX_PRINCIPALS + 1)]
    inputs = org_inputs() | {
        "collaborators": listing(many),
        "teams": listing([]),
        "team_tree": None,
    }
    assert len(evaluate(inputs).principals) == MAX_PRINCIPALS
    over = inputs | {"collaborators": listing([*many, collaborator(MAX_PRINCIPALS + 1)])}
    assert unknown(over) == TOO_MANY
    internal = org_inputs("internal") | {
        "collaborators": listing(many[:-1]),
        "teams": listing([]),
        "team_tree": None,
    }
    assert len(evaluate(internal).principals) == MAX_PRINCIPALS
    internal["collaborators"] = listing(many)
    assert unknown(internal) == TOO_MANY
    # Teams count towards the bound too: 49 999 users and two teams (a parent and its child).
    granted_tree = org_inputs() | {
        "collaborators": listing(many[:-1]),
        "teams": listing([repo_team(1)]),
        "team_tree": tree([tree_entry(1, None), tree_entry(2, 1)]),
    }
    assert unknown(granted_tree) == TOO_MANY
