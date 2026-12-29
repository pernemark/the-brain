"""What the mapping is told about a :class:`~.oracle_world.Universe` (M06-11 criterion 8).

Synthetic. Holders, role actors, level members, comment visibility, group members and users are
written as payloads in the documented shapes and read by the package's parsers, so the oracle
judges the parsers together with the mapping.
"""

from __future__ import annotations

from typing import Any

from brain.connectors.jiracloud import (
    NO_SECURITY,
    NOBODY,
    AccessRequest,
    FieldValue,
    Grants,
    Holder,
    Membership,
    RoleActors,
    RoleRef,
    UserRef,
    UserState,
    parse_browse_grants,
    parse_comment_visibility,
    parse_group_members,
    parse_level_members,
    parse_role_actors,
    parse_user,
)
from tests.connectors.jiracloud.builders import (
    PROJECT_ID,
    at,
    comment,
    grants,
    issue,
    level,
    project,
    request,
)
from tests.connectors.jiracloud.oracle_world import APP, Pair, Universe, account_id

LEVEL = "10020"


def told_id(u: Universe, index: int) -> str:
    return "unknown" if index in u.lost_ids else account_id(index)


def user_payload(u: Universe, index: int) -> dict[str, Any]:
    found: dict[str, Any] = {"accountId": told_id(u, index), "displayName": "Synthetic Person"}
    state = u.told_states[index]
    if state != "none":
        found["active"] = u.active[index]
    if state == "full":
        found["accountType"] = u.kinds[index]
    return found


def parameter_for(u: Universe, kind: str) -> str:
    """A ``parameter`` that would reach somebody else if it were read in place of ``value``."""
    if kind == "group":
        return u.names[u.rng.choice(sorted(u.members))]
    if kind == "user":
        return account_id(u.rng.randrange(u.users))
    if kind == "projectRole":
        return u.rng.choice(sorted(u.roles))
    return APP


def holder_payload(u: Universe, pair: Pair, *, in_level: bool) -> dict[str, Any]:
    kind, what = pair
    if kind == "authenticated":
        return {"type": "applicationRole"}
    if kind in ("anyone", "reporter", "assignee", "projectLead"):
        return {"type": kind}
    if kind not in ("app", "group", "user", "projectRole") and not kind.endswith("CustomField"):
        return {"type": kind}
    named = "applicationRole" if kind == "app" else kind
    value = told_id(u, int(what)) if kind == "user" else what
    found: dict[str, Any] = {"type": named, "value": value, "parameter": parameter_for(u, kind)}
    if kind == "group":
        found["group"] = {"groupId": what, "name": u.names[what]}
    if kind == "user":
        found["user"] = user_payload(u, int(what))
        if in_level:
            del found["value"]
    if pair in u.nameless:
        for key in ("value", "user", "group"):
            found.pop(key, None)
    return found


def browse_grants(u: Universe) -> Grants:
    shown = [p for p in u.browse if u.browse_complete or p not in u.hidden]
    listed = [
        {"permission": "BROWSE_PROJECTS", "holder": holder_payload(u, p, in_level=False)}
        for p in shown
    ]
    other = {"permission": "ADMINISTER_PROJECTS", "holder": {"type": "anyone"}}
    parsed = parse_browse_grants({"permissions": [other, *listed]})
    return grants(*parsed, complete=u.browse_complete)


def level_holders(u: Universe) -> tuple[Holder, ...]:
    assert u.security is not None
    values = [
        {"id": n, "issueSecurityLevelId": int(LEVEL), "holder": holder_payload(u, p, in_level=True)}
        for n, p in enumerate(u.security)
    ]
    other = {"id": 99, "issueSecurityLevelId": 10021, "holder": {"type": "anyone"}}
    return parse_level_members({"values": [*values, other]}, LEVEL)


def role_payload(u: Universe, role_id: str) -> dict[str, Any]:
    users, groups = u.roles[role_id]
    actors: list[dict[str, Any]] = [
        {"type": "atlassian-user-role-actor", "actorUser": {"accountId": told_id(u, i)}}
        for i in sorted(users)
    ]
    actors += [
        {
            "type": "atlassian-group-role-actor",
            "name": u.names[g],
            "actorGroup": {"groupId": g, "name": u.names[g]},
        }
        for g in sorted(groups)
    ]
    return {"id": int(role_id), "name": f"role {role_id}", "actors": actors}


def visibility_payload(u: Universe) -> dict[str, Any]:
    if u.visibility is None:
        return {}
    kind, ident = u.visibility
    if kind == "role":
        return {"visibility": {"type": "role", "value": f"role {ident}"}}
    found = {"type": "group", "value": u.names[ident]}
    if u.visibility_id_given:
        found["identifier"] = ident
    return {"visibility": found}


def memberships(u: Universe) -> list[Membership]:
    found = []
    for group, complete in sorted(u.listed_groups.items()):
        indexes = sorted(u.members[group])
        shown = indexes if complete else indexes[:-1]
        page = parse_group_members({"values": [user_payload(u, i) for i in shown]})
        ids = [m.value for m in page if m.value is not None]
        found.append(Membership(group, ids, complete, at(10)))
    return found


def states(u: Universe) -> list[UserState]:
    found = []
    for index in range(u.users):
        if u.told_states[index] == "none" or index in u.lost_ids:
            continue
        ref = parse_user(user_payload(u, index))
        assert ref.value is not None
        found.append(UserState(ref.value, ref.active, ref.account_type, at(10)))
    return found


def to_request(u: Universe) -> AccessRequest:
    def ref(index: int) -> UserRef:
        return UserRef(told_id(u, index))

    def person(index: int | None) -> UserRef | Any:
        return NOBODY if index is None else ref(index)

    browse = project(
        grants_value=browse_grants(u),
        levels=[LEVEL],
        roles=[RoleRef(r, f"role {r}") for r in sorted(u.roles)],
        lead_ref=ref(u.lead),
    )
    fields = [
        FieldValue("customfield_1", tuple(ref(i) for i in sorted(u.user_field))),
        FieldValue("customfield_2", (), tuple(sorted(u.group_field))),
    ]
    the_issue = issue(
        NO_SECURITY if u.security is None else LEVEL,
        reporter_ref=person(u.reporter) if u.context_given else None,
        assignee_ref=person(u.assignee) if u.context_given else None,
        fields=fields if u.context_given else (),
    )
    roles = [
        RoleActors(PROJECT_ID, parse_role_actors(role_payload(u, r)), at(10))
        for r in sorted(u.listed_roles)
    ]
    security = None
    if u.security is not None:
        security = level(LEVEL, *level_holders(u), complete=u.level_complete)
    visibility = parse_comment_visibility({"id": "30000", **visibility_payload(u)})
    return request(
        browse,
        kind=u.kind,
        issue_value=None if u.kind == "project" else the_issue,
        comment_value=comment(visibility) if u.kind == "comment" else None,
        security_level=security,
        roles=roles,
        memberships=memberships(u),
        user_states=states(u),
    )
