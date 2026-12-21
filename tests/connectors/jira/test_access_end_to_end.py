"""``permissions()`` end to end against M06-5's oracle (M06-6 criterion 12).

Synthetic: M06-5's seeded universes (``tests/connectors/jira/test_access_oracle.py``) with full
knowledge, served over the replay transport as a Jira site under ``jira.example.test``, the level
grants and the site setting given by a synthetic ``PermissionReads``. The connector reads them over
HTTP; the result must equal ``map_access`` on the oracle's own request for the same universe, and
every holder of every principal must be a true reader.

Two adjustments keep the HTTP input and the oracle's request the same input: a role's user actors
are left out (the documentation does not say whether a user actor's ``name`` is a key or a
username, so the connector reads them as unresolved users, which grants nothing), and universes
whose level names a custom field that no browse grant names are skipped (the connector reads only
the custom fields the browse grants name; such a level gives ``issue_context_unknown``, narrower).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from brain.connectors.jira import Grants, Holder, SecurityLevel, map_access
from brain.connectors.jira.access_policy import needed
from brain.core.connector_api import (
    PUBLIC,
    ItemRef,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    check_namespaces,
)
from brain.testing.connector_contract_evidence import check_evidence

from .server import (
    INSTANCE,
    NOW,
    FakeSite,
    Reads,
    comment,
    connector,
    grant,
    issue,
    project,
    serve,
    source,
)
from .test_access_oracle import ANON, Universe, build, readers, to_holder, to_request

pytestmark = pytest.mark.anyio
Json = Any
PID, IID, CID = "10000", "20000", "30000"
LEVEL = "10100"
REFS = {
    "project": ItemRef(f"project:{PID}", "ALPHA"),
    "issue": ItemRef(IID, "ALPHA/ALPHA-1"),
    "comment": ItemRef(f"comment:{CID}", f"ALPHA/ALPHA-1/comment-{CID}"),
}
CUSTOM = ("userCustomField", "groupCustomField")


def _role_id(name: str) -> str:
    return str(10000 + int(name[1:]))


def _user(u: Universe, i: int) -> Json:
    return {"key": f"k{i}"} if u.mode[i] == "key" else {"name": f"n{i}"}


def _holder(u: Universe, kind: str, parameter: str | None) -> Json:
    if kind == "authenticated":
        return {"type": "applicationRole"}
    if kind == "user":
        return {"type": "user", "parameter": "x", "user": _user(u, int(str(parameter)))}
    if kind == "projectRole":
        return {"type": "projectRole", "parameter": _role_id(str(parameter))}
    if parameter is None:
        return {"type": kind}
    return {"type": kind, "parameter": parameter}


def usable(u: Universe) -> Universe | None:
    """The universe with role user actors left out, or None when it cannot be served as is."""
    browse = {k for k, _ in u.browse}
    if any(k in CUSTOM and k not in browse for k, _ in u.security or []):
        return None
    return replace(u, roles={r: (set(), groups) for r, (_, groups) in u.roles.items()})


def serve_universe(u: Universe) -> tuple[FakeSite, Reads]:
    person = {i: {"key": f"k{i}", "name": f"JIRA-CANARY-40-{i}"} for i in range(u.users)}
    fields: dict[str, Json] = {
        "reporter": None if u.reporter is None else person[u.reporter],
        "assignee": None if u.assignee is None else person[u.assignee],
        "customfield_1": [person[i] for i in sorted(u.user_field)],
        "customfield_2": [{"name": g} for g in sorted(u.group_field)],
    }
    if u.security is not None:
        fields["security"] = {"id": LEVEL}
    visibility: Json = None
    if u.visibility is not None:
        kind, name, _ = u.visibility
        visibility = {"type": kind, "value": name if kind == "group" else f"role {name}"}
    note = comment(CID) if visibility is None else comment(CID, visibility=visibility)
    roles = {
        (PID, _role_id(r)): {
            "id": int(_role_id(r)),
            "name": f"role {r}",
            "actors": [
                {"type": "atlassian-group-role-actor", "name": g, "displayName": "JIRA-CANARY-41"}
                for g in sorted(groups)
            ],
        }
        for r, (_, groups) in u.roles.items()
    }
    site = FakeSite(
        projects=[project(PID, "ALPHA", lead=person[u.lead])],
        issues=[issue(IID, "ALPHA-1", PID, **fields)],
        comments={IID: [note]},
        grants={PID: [grant(_holder(u, k, p)) for k, p in u.browse]},
        levels={PID: [LEVEL]},
        roles=roles,
        role_list=[{"id": int(_role_id(r)), "name": f"role {r}"} for r in sorted(u.roles)],
        groups={g: [person[i] for i in sorted(m)] for g, m in u.members.items()},
        users={f"k{i}": {"key": f"k{i}", "active": u.active[i]} for i in range(u.users)},
        names={
            f"n{i}": {"name": f"n{i}", "key": f"k{i}", "active": u.active[i]}
            for i in range(u.users)
        },
    )
    reads = Reads(anonymous=u.site_on)
    if u.security is not None:
        holders = tuple(
            Holder(k, _role_id(str(p))) if k == "projectRole" else to_holder(u, k, p)
            for k, p in u.security
        )
        reads.levels[(PID, LEVEL)] = SecurityLevel(LEVEL, Grants(holders, True, NOW))
    return site, reads


async def evidence_of(site: FakeSite, reads: Reads, kind: str) -> PermissionEvidence | None:
    try:
        return await connector(reads).permissions(source(serve(site), "ALPHA"), REFS[kind])
    except PermissionUnknown:
        return None


def held_by(u: Universe, principal: Principal) -> set[int]:
    """The oracle's holders of a principal, for this site's instance key."""
    active = {i for i in range(u.users) if u.active[i]}
    if principal.value == PUBLIC:
        return active | {ANON}
    ident = principal.value.split(f"/{INSTANCE}", 1)[1].lstrip("/")
    if principal.kind == "authenticated":
        return active
    if principal.kind == "group":
        return u.members[ident] & active
    assert principal.kind == "user", principal
    return {int(ident[1:])} & active


def expected(u: Universe) -> frozenset[Principal]:
    """``map_access`` on the oracle's request for ``u``, for this site's instance key, given the
    memberships the connector reads: those of the groups that are not sound (decision 3)."""
    told = replace(to_request(u), instance=INSTANCE)
    read = set(needed(told).groups)
    listed = tuple(m for m in told.memberships if m.group in read)
    return map_access(replace(told, memberships=listed)).evidence.principals


def holders(u: Universe, evidence: PermissionEvidence) -> set[int]:
    return set().union(*(held_by(u, p) for p in evidence.principals))


def _universes(count: int, offset: int) -> list[Universe]:
    found: list[Universe] = []
    seed = offset
    while len(found) < count:
        u = usable(build(seed, True))
        seed += 1
        if u is not None:
            found.append(u)
    return found


async def test_sound_and_equal_to_the_mapping() -> None:
    checked = 0
    for u in _universes(220, 500_000):
        site, reads = serve_universe(u)
        found = await evidence_of(site, reads, u.kind)
        assert found is not None, u
        check_namespaces(found, frozenset({"jira"}))
        check_evidence(found, "jira", frozenset({"jira"}), None, denied=False)
        assert found.principals == expected(u), u
        assert found.read_at == NOW
        assert holders(u, found) <= readers(u), u
        checked += 1
    assert checked >= 200


def _narrowed(u: Universe) -> list[tuple[str, Universe, FakeSite, Reads]]:
    found: list[tuple[str, Universe, FakeSite, Reads]] = []
    site, reads = serve_universe(u)
    if len(u.browse) > 1:
        cut = replace(u, browse=u.browse[1:])
        found.append(("remove a grant", cut, *serve_universe(cut)))
    if u.kind != "project" and u.security is None:
        level = replace(u, security=[("group", sorted(u.members)[0])])
        found.append(("set a level", level, *serve_universe(level)))
    if u.kind == "comment" and u.visibility is None:
        shut = replace(u, visibility=("group", sorted(u.members)[-1], False))
        found.append(("restrict the comment", shut, *serve_universe(shut)))
    for g in sorted(u.members):
        if u.members[g]:
            cut_site, cut_reads = serve_universe(u)
            cut_site.groups[g] = [*cut_site.groups[g], {"name": "JIRA-CANARY-42 without a key"}]
            found.append(("cut a listing", u, cut_site, cut_reads))
            break
    for i in range(u.users):
        if u.active[i]:
            off_site, off_reads = serve_universe(u)
            off_site.users[f"k{i}"]["active"] = False
            off_site.names[f"n{i}"]["active"] = False
            found.append((f"deactivate k{i}", u, off_site, off_reads))
            break
    del site, reads
    return found


async def test_changes_only_narrow_holders() -> None:
    checked = 0
    for u in _universes(220, 600_000):
        site, reads = serve_universe(u)
        before = await evidence_of(site, reads, u.kind)
        assert before is not None
        held = holders(u, before)
        old = {p.value for p in before.principals}
        for name, changed, changed_site, changed_reads in _narrowed(u):
            after = await evidence_of(changed_site, changed_reads, changed.kind)
            checked += 1
            if after is None:
                continue  # unknown is narrower than any evidence
            assert holders(u, after) <= held, (name, u)
            for principal in after.principals:
                assert principal.value in old or held_by(u, principal) <= held, (name, u)
            if name.startswith("deactivate"):
                key = name.split()[1]
                assert all(not p.value.endswith(f"/{key}") for p in after.principals), u
    assert checked >= 400
