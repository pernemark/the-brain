"""The Jira permission mapping (M06-5 criteria 3, 4, 5, 7, 8, 11, 13 and 15).

Synthetic: invented groups, users such as ``synthetic-user-1``, the host ``jira.example.test``
(RFC 2606). Nothing is recorded from a real installation.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from brain.connectors.jira import (
    MAX_LISTING,
    MAX_PRINCIPALS,
    NO_SECURITY,
    NO_VISIBILITY,
    NOBODY,
    REASONS,
    AccessRequest,
    AccessResult,
    FieldValue,
    Holder,
    RoleRef,
    map_access,
    parse_browse_grants,
    with_users,
)
from brain.core.connector_api import (
    PUBLIC,
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    check_namespaces,
)
from brain.testing.connector_contract_evidence import check_evidence
from tests.connectors.jira.builders import (
    AUTH,
    INSTANCE,
    A,
    G,
    U,
    actors,
    anyone,
    app,
    assignee,
    at,
    authenticated,
    by_name,
    comment,
    grants,
    group,
    group_field,
    group_vis,
    issue,
    lead,
    level,
    lookup,
    membership,
    principals,
    project,
    reasons,
    ref,
    reporter,
    request,
    role,
    role_vis,
    site,
    state,
    user,
    user_field,
)
from tests.connectors.jira.cases import raising, too_many, unknown_states, unmapped

U1, U2, U3 = "synthetic-user-1", "synthetic-user-2", "synthetic-user-3"


def _holds_anyone(holders: object) -> bool:
    return any(type(h) is Holder and h.type == "anyone" for h in holders)  # type: ignore[attr-defined]


def _public_allowed(value: AccessRequest) -> bool:
    """Decision 6, checked from the input alone."""
    if value.site.anonymous is not True or value.project.browse is None:
        return False
    if not _holds_anyone(value.project.browse.holders):
        return False
    if value.kind != "project" and value.issue is not None and value.issue.security != NO_SECURITY:
        level_value = value.security_level
        if level_value is None or not _holds_anyone(level_value.grants.holders):
            return False
    return value.kind != "comment" or (
        value.comment is not None and value.comment.visibility is NO_VISIBILITY
    )


def run(value: AccessRequest) -> AccessResult:
    """``map_access``, with decision 6 asserted on every result this module sees."""
    result = map_access(value)
    found = principals(result)
    if PUBLIC in found:
        assert found == {PUBLIC}
        assert _public_allowed(value)
    assert set(dict(result.reasons)) <= REASONS
    assert result.exact == (not result.reasons)
    return result


def got(value: AccessRequest) -> set[str]:
    return principals(run(value))


def secured(*browse: Holder, holders: tuple[Holder, ...], **kwargs: object) -> AccessRequest:
    """An issue with security level ``L1`` whose holders are ``holders``."""
    kwargs.setdefault("issue_value", issue("L1"))
    return request(
        project(*browse, levels=["L1"]),
        security_level=level("L1", *holders),
        **kwargs,  # type: ignore[arg-type]
    )


# --- criterion 3: items not mapped ------------------------------------------------------------


@pytest.mark.parametrize(
    "label", ["service desk project", "invented project type", "archived project"]
)
def test_unmapped_projects_are_unknown(label: str) -> None:
    value = dict(unmapped())[label]
    assert type(value) is AccessRequest
    for kind in ("project", "issue", "comment"):
        changed = replace(value, kind=kind)
        if kind == "project":
            changed = replace(changed, issue=None, comment=None)
        elif kind == "issue":
            changed = replace(changed, comment=None)
        with pytest.raises(PermissionUnknown):
            run(changed)


def test_archived_issue_is_unknown() -> None:
    cases = dict(unmapped())
    for label in ("archived issue", "archived issue of a comment"):
        with pytest.raises(PermissionUnknown):
            run(cases[label])  # type: ignore[arg-type]


def test_mismatched_ids_are_unknown() -> None:
    cases = dict(unmapped())
    for label in ("issue of another project", "comment of another issue"):
        with pytest.raises(PermissionUnknown):
            run(cases[label])  # type: ignore[arg-type]


def test_software_and_business_are_mapped_alike() -> None:
    for kind in ("software", "business"):
        assert got(request(project(group("staff"), kind=kind))) == {G("staff")}
        assert got(request(project(group("staff"), kind=kind), kind="comment")) == {G("staff")}


# --- criterion 4: levels and holders ----------------------------------------------------------


def test_project_gets_browse_holders() -> None:
    value = request(project(group("dev"), user(U1), app("software-app")))
    result = run(value)
    assert principals(result) == {G("dev"), U(U1), A("software-app")}
    assert result.exact
    assert got(request(project(group("dev"), authenticated()))) == {AUTH}


def test_issue_without_security_gets_browse_holders() -> None:
    browse = project(group("dev"), user(U1))
    assert got(request(browse, kind="issue")) == {G("dev"), U(U1)}
    assert got(request(browse, issue_value=issue(NO_SECURITY))) == {G("dev"), U(U1)}


def test_security_level_intersects_browse() -> None:
    value = secured(group("a"), group("b"), holders=(group("b"),))
    result = run(value)
    assert principals(result) == {G("b")}
    assert reasons(result) == {"membership_unknown": 1}  # who is in a is not read: inexact


def test_comment_visibility_intersects_issue() -> None:
    roles = [actors("R1", [ref(U1)], ["b"])]
    names = [RoleRef("R1", "Developers")]
    states = [state(U1)]
    for visibility, expected in (
        (group_vis("b"), {G("b")}),
        (role_vis("R1"), {G("b")}),
        (role_vis(name="Developers"), {G("b")}),
    ):
        plain = request(
            project(group("a"), group("b"), user(U1), roles=names),
            comment_value=comment(visibility),
            roles=roles,
            user_states=states,
        )
        found = got(plain)
        if visibility == group_vis("b"):
            assert found == expected
        else:
            assert found == expected | {U(U1)}
        with_level = request(
            project(group("a"), group("b"), user(U1), roles=names, levels=["L1"]),
            issue_value=issue("L1"),
            security_level=level("L1", group("a")),
            comment_value=comment(visibility),
            roles=roles,
            user_states=states,
        )
        assert got(with_level) == set()  # a and b are disjoint levels: nobody is sound


def test_role_expands_to_actors() -> None:
    value = request(
        project(role("R1")),
        roles=[actors("R1", [ref(U1)], ["dev"]), actors("R2", [ref(U2)], ["ops"])],
    )
    assert got(value) == {G("dev"), U(U1)}
    other = actors("R1", [ref(U3)], ["qa"], project_id="99999")
    with pytest.raises(PermissionUnknown):
        run(request(project(role("R1")), roles=[other]))
    result = run(request(project(role("R1"))))
    assert principals(result) == set()
    assert reasons(result) == {"role_unknown": 1}


def test_reporter_assignee_lead() -> None:
    browse = project(reporter(), assignee(), lead(), lead_ref=ref(U3))
    value = request(browse, issue_value=issue(reporter_ref=ref(U1), assignee_ref=ref(U2)))
    result = run(value)
    assert principals(result) == {U(U1), U(U2), U(U3)}
    assert result.exact
    empty = run(request(project(reporter(), assignee()), issue_value=issue()))
    assert principals(empty) == set()
    assert empty.exact  # explicitly unassigned: nobody, and exact
    unknown = run(
        request(
            project(reporter(), assignee()), issue_value=issue(reporter_ref=None, assignee_ref=None)
        )
    )
    assert principals(unknown) == set()
    assert reasons(unknown) == {"issue_context_unknown": 2}
    no_lead = run(request(project(lead())))
    assert reasons(no_lead) == {"user_unresolved": 1}


def test_issue_context_holders_drop_for_project() -> None:
    holders = (reporter(), assignee(), user_field("customfield_1"), group_field("customfield_2"))
    result = run(request(project(group("dev"), *holders)))
    assert principals(result) == {G("dev")}
    assert reasons(result) == {"issue_context_absent": 4}


def test_custom_field_holders() -> None:
    fields = [
        FieldValue("customfield_1", (ref(U1),), ()),
        FieldValue("customfield_2", (), ("dev",)),
    ]
    browse = project(user_field("customfield_1"), group_field("customfield_2"))
    result = run(request(browse, issue_value=issue(fields=fields)))
    assert principals(result) == {U(U1), G("dev")}
    assert result.exact
    missing = run(request(browse, issue_value=issue()))
    assert principals(missing) == set()
    assert reasons(missing) == {"issue_context_unknown": 2}
    empty = [FieldValue("customfield_1"), FieldValue("customfield_2")]
    assert run(request(browse, issue_value=issue(fields=empty))).exact


UNRECOGNISED = (
    Holder("sd.customer.portal.only"),
    Holder("reporterWithCreatePermission"),
    Holder("assigneeWithAssignablePermission"),
    Holder("synthetic-unknown-word"),
    Holder("group"),
    Holder("group", ""),
    Holder("applicationRole", ""),
    Holder("projectRole"),
    Holder("userCustomField"),
)


@pytest.mark.parametrize(
    "holder", UNRECOGNISED, ids=[f"{h.type}-{h.parameter}" for h in UNRECOGNISED]
)
def test_unrecognised_holders_drop(holder: Holder) -> None:
    for kind in ("project", "issue"):
        result = run(request(project(holder), kind=kind))
        assert principals(result) == set()
        expected = (
            "issue_context_absent"
            if kind == "project" and holder.type == "userCustomField"
            else "holder_unrecognised"
        )
        assert reasons(result) == {expected: 1}
        secured_value = secured(authenticated(), holders=(holder,))
        assert principals(run(secured_value)) == set()


def test_level_with_only_dropped_holders_stays() -> None:
    result = run(secured(authenticated(), holders=(role("R9"),)))
    assert principals(result) == set()
    assert not result.exact
    assert AUTH not in principals(result)


# --- criterion 5: soundness and minimising ----------------------------------------------------


def test_authenticated_covers_groups_and_users() -> None:
    assert got(secured(authenticated(), holders=(group("g"),))) == {G("g")}
    assert got(secured(anyone(), holders=(group("g"), user(U1)))) == {G("g"), U(U1)}


def test_app_does_not_cover_a_group() -> None:
    result = run(secured(app("k"), holders=(group("g"),), memberships=[membership("g", [U1])]))
    assert G("g") not in principals(result)
    assert principals(result) == set()
    assert not result.exact


def test_user_qualifies_through_membership() -> None:
    value = secured(
        group("a"),
        holders=(user(U1), user(U2)),
        memberships=[membership("a", [U1, U3])],
    )
    assert got(value) == {U(U1)}


def test_user_without_membership_data_is_dropped() -> None:
    result = run(secured(group("a"), holders=(user(U1), user(U2))))
    assert principals(result) == set()
    assert reasons(result) == {"membership_unknown": 1}


def test_member_of_emitted_group_is_not_repeated() -> None:
    value = secured(
        group("a"), user(U1), holders=(group("a"), user(U1)), memberships=[membership("a", [U1])]
    )
    assert got(value) == {G("a")}


def test_authenticated_result_is_exactly_one_principal() -> None:
    value = secured(authenticated(), group("a"), user(U1), app("k"), holders=(anyone(), group("b")))
    assert got(value) == {AUTH}
    value = secured(authenticated(), group("a"), user(U1), holders=(group("b"),))
    assert got(value) == {G("b")}


def test_user_state_decides() -> None:
    inactive = run(request(project(user(U1, False))))
    assert principals(inactive) == set()
    assert inactive.exact
    unknown = run(request(project(user(U1, None))))
    assert reasons(unknown) == {"user_state_unknown": 1}
    from_states = run(request(project(user(U1, None)), user_states=[state(U1)]))
    assert principals(from_states) == {U(U1)}
    denied = run(request(project(user(U1, True)), user_states=[state(U1, False)]))
    assert principals(denied) == set()


def test_by_name_references_resolve_only_through_lookups() -> None:
    holders = (Holder("user", None, by_name("alias-1")),)
    result = run(request(project(*holders)))
    assert principals(result) == set()
    assert reasons(result) == {"user_unresolved": 1}
    resolved = with_users(holders, [lookup("alias-1", U1)])
    assert got(request(project(*resolved))) == {U(U1)}


# --- criterion 7: anonymous and public --------------------------------------------------------


def test_anyone_with_site_on_is_public() -> None:
    value = request(project(anyone(), group("a"), user(U1)), site_value=site(True))
    result = run(value)
    assert principals(result) == {PUBLIC}
    assert result.exact


def test_anyone_with_security_level_is_not_public() -> None:
    value = secured(anyone(), holders=(group("b"),), site_value=site(True))
    assert got(value) == {G("b")}


def test_anyone_in_every_level_is_public() -> None:
    value = secured(anyone(), holders=(anyone(), group("b")), site_value=site(True))
    assert got(value) == {PUBLIC}


def test_comment_visibility_is_never_public() -> None:
    for visibility in (group_vis("b"), role_vis("R1")):
        value = request(
            project(anyone()),
            comment_value=comment(visibility),
            roles=[actors("R1", [], ["b"])],
            site_value=site(True),
        )
        assert got(value) == {G("b")}


def test_site_off_gives_authenticated_exact() -> None:
    result = run(request(project(anyone()), site_value=site(False)))
    assert principals(result) == {AUTH}
    assert result.exact


def test_site_unknown_gives_authenticated_inexact() -> None:
    result = run(request(project(anyone()), site_value=site(None)))
    assert principals(result) == {AUTH}
    assert reasons(result) == {"anonymous_unknown": 1}


SITE_CASES = {
    "site not Site",
    "site flag bool subclass",
    "naive time",
    "foreign zone",
    "future time",
    "time not datetime",
}


BROWSE_CASES = {
    "browse absent",
    "browse incomplete and empty",
    "browse over the bound",
    "too many principals",
}


def test_no_error_path_gives_public() -> None:
    """Every raising input still raises with the site on and, where the error is not in the
    browse grants, with ``anyone`` browsing; ``run`` checks decision 6 on every returned result."""
    for label, value in raising():
        variants = [value]
        if type(value) is AccessRequest and label not in SITE_CASES:
            variants.append(replace(value, site=site(True)))  # still raises with the site on
            if type(value.project).__name__ == "Project" and label not in BROWSE_CASES:
                public = replace(value.project, browse=grants(anyone()))
                variants.append(replace(value, site=site(True), project=public))
        for variant in variants:
            with pytest.raises(PermissionUnknown):
                run(variant)  # type: ignore[arg-type]


# --- criterion 8: unknown states raise --------------------------------------------------------


def _states(prefix: str) -> list[tuple[str, object]]:
    return [(label, value) for label, value in unknown_states() if label.startswith(prefix)]


def test_unknown_browse_is_unknown() -> None:
    for _, value in _states("browse"):
        with pytest.raises(PermissionUnknown):
            run(value)  # type: ignore[arg-type]


def test_unknown_security_is_unknown() -> None:
    cases = _states("security") + _states("level")
    assert len(cases) == 6
    for _, value in cases:
        with pytest.raises(PermissionUnknown):
            run(value)  # type: ignore[arg-type]


def test_unknown_visibility_is_unknown() -> None:
    for _, value in _states("visibility"):
        with pytest.raises(PermissionUnknown):
            run(value)  # type: ignore[arg-type]


def test_incomplete_listing_keeps_entries_and_is_inexact() -> None:
    browse = project(grants_value=grants(group("a"), complete=False))
    result = run(request(browse))
    assert principals(result) == {G("a")}
    assert reasons(result) == {"listing_incomplete": 1}
    value = request(
        project(group("a"), levels=["L1"]),
        issue_value=issue("L1"),
        security_level=level("L1", group("a"), complete=False),
    )
    assert reasons(run(value)) == {"listing_incomplete": 1}
    partial = secured(
        group("a"), holders=(user(U1),), memberships=[membership("a", [U1], complete=False)]
    )
    assert reasons(run(partial)) == {"listing_incomplete": 1}


def test_bounds() -> None:
    members = [f"member-{n}" for n in range(MAX_LISTING)]
    value = secured(group("a"), holders=(user(U1),), memberships=[membership("a", members)])
    assert got(value) == set()  # 100,000 entries: read
    over = replace(value, memberships=(membership("a", [*members, "one-more"]),))
    with pytest.raises(PermissionUnknown):
        run(over)
    assert len(got(too_many("b", MAX_PRINCIPALS))) == MAX_PRINCIPALS
    with pytest.raises(PermissionUnknown):
        run(too_many("b", MAX_PRINCIPALS + 1))


def test_unresolved_role_visibility_is_nobody() -> None:
    for names in (
        [RoleRef("R1", "Developers")],
        [RoleRef("R1", "Team"), RoleRef("R2", "Team")],
        None,
    ):
        value = request(
            project(group("a"), roles=names),
            comment_value=comment(role_vis(name="Team")),
            roles=[actors("R1", [], ["a"]), actors("R2", [], ["a"])],
            memberships=[membership("a", [])],
        )
        result = run(value)
        assert principals(result) == set()
        assert reasons(result) == {"role_unresolved": 1}
    unknown = request(
        project(group("a")),
        comment_value=comment(role_vis("R7")),
        memberships=[membership("a", [])],
    )
    assert reasons(run(unknown)) == {"role_unknown": 1}


# --- criterion 11: namespace confinement -------------------------------------------------------


SPOOFS = (
    "confluence:group/x",
    "user:id/x",
    "public",
    "x/authenticated",
    "dev\njira:group/x",
    "jira:group/",
    "jira:authenticated/x",
)


def test_names_cannot_spoof_another_namespace() -> None:
    for text in SPOOFS:
        folded = text.lower()
        value = request(
            project(group(folded), user(text), app(text)),
            user_states=[state(text)],
        )
        found = run(value).evidence
        check_namespaces(found, frozenset({"jira"}))
        assert len(found.principals) == 3
        for principal in found.principals:
            assert principal.namespace == "jira"
            assert principal.kind in ("group", "user", "app")
            assert principal.value.startswith(f"jira:{principal.kind}/{INSTANCE}/")
            assert "/" not in principal.value.split(f"{INSTANCE}/", 1)[1]
        assert PUBLIC not in {p.value for p in found.principals}


# --- criterion 13: freshness ------------------------------------------------------------------


def _fresh_request(oldest: str) -> AccessRequest:
    def when(part: str) -> datetime:
        return at(1) if part == oldest else at(30)

    holders = (
        group("a"),
        role("R1"),
        Holder("user", None, replace(by_name("alias-1"), read_at=None)),
    )
    resolved = with_users(holders, [lookup("alias-1", U2, True, when("lookup"))])
    return request(
        project(
            grants_value=grants(*resolved, read_at=when("grants")),
            levels=["L1"],
            read_at=when("project"),
        ),
        issue_value=issue("L1", read_at=when("issue")),
        comment_value=comment(read_at=when("comment")),
        security_level=level("L1", group("a"), user(U1), user(U2), read_at=when("level")),
        roles=[actors("R1", [ref(U1)], [], read_at=when("role"))],
        memberships=[membership("a", [U1], read_at=when("membership"))],
        user_states=[state(U1, read_at=when("state"))],
        site_value=site(False, read_at=when("site")),
    )


PARTS = (
    "project",
    "grants",
    "role",
    "issue",
    "level",
    "comment",
    "membership",
    "state",
    "lookup",
    "site",
)


@pytest.mark.parametrize("oldest", PARTS)
def test_read_at_is_the_oldest_part(oldest: str) -> None:
    result = run(_fresh_request(oldest))
    assert result.evidence.read_at == at(1)
    assert type(result.evidence.read_at) is datetime
    assert result.evidence.read_at.tzinfo is UTC
    assert run(_fresh_request("none")).evidence.read_at == at(30)


def test_future_part_is_unknown() -> None:
    later = datetime.now(UTC) + timedelta(minutes=5)
    value = _fresh_request("none")
    for changed in (
        replace(value, site=site(False, later)),
        replace(value, memberships=(membership("a", [U1], read_at=later),)),
        replace(value, user_states=(state(U1, read_at=later),)),
    ):
        with pytest.raises(PermissionUnknown):
            run(changed)


# --- criterion 15: the result type ------------------------------------------------------------


def test_result_types() -> None:
    result = run(
        secured(group("a"), holders=(group("a"), user(U1)), memberships=[membership("a", [])])
    )
    assert type(result) is AccessResult
    assert type(result.evidence) is PermissionEvidence
    assert type(result.exact) is bool
    assert type(result.reasons) is tuple
    assert type(result.evidence.principals) is frozenset
    assert all(type(p) is Principal for p in result.evidence.principals)
    check_evidence(result.evidence, "sample", frozenset({"jira"}), None, denied=False)
    listings = [membership("a", []), membership("b", [])]
    empty = run(secured(group("a"), holders=(group("b"),), memberships=listings))
    assert principals(empty) == set()
    assert empty.exact  # every level known, nobody sound
    dropped = run(request(project(group("a"), user(None))))
    assert dropped.exact is False


def test_parsed_grants_map() -> None:
    payload = {
        "permissions": [
            {"holder": {"type": "group", "parameter": "Dev-Team"}, "permission": "BROWSE_PROJECTS"},
            {
                "holder": {"type": "group", "parameter": "admins"},
                "permission": "ADMINISTER_PROJECTS",
            },
        ]
    }
    holders = parse_browse_grants(payload)
    assert got(request(project(*holders))) == {G("dev-team")}
    assert NOBODY is not None


# --- M06-6 criterion 14: hardening of M06-5 ----------------------------------------------------


def test_custom_field_kinds_do_not_cross() -> None:
    """(a) A user field holding a group, or a group field holding a user, gives nobody."""
    crossed = [
        FieldValue("customfield_1", (), ("dev",)),
        FieldValue("customfield_2", (ref(U1),), ()),
    ]
    browse = project(user_field("customfield_1"), group_field("customfield_2"))
    result = run(
        request(browse, issue_value=issue(fields=crossed), memberships=[membership("dev", [U1])])
    )
    assert principals(result) == set()
    straight = [
        FieldValue("customfield_1", (ref(U1),), ()),
        FieldValue("customfield_2", (), ("dev",)),
    ]
    assert got(request(browse, issue_value=issue(fields=straight))) == {U(U1), G("dev")}


def test_user_key_case_sensitive() -> None:
    """(b) User keys match by exact case: in states, memberships and lookups."""
    folded = U1.upper()
    unknown = run(request(project(user(U1, None)), user_states=[state(folded)]))
    assert principals(unknown) == set()
    assert reasons(unknown) == {"user_state_unknown": 1}
    member = run(
        request(
            project(group("a"), user(U1), levels=["L1"]),
            security_level=level("L1", group("a")),
            issue_value=issue("L1"),
            memberships=[membership("a", [folded])],
        )
    )
    assert U(U1) not in principals(member)
    assert got(request(project(user(U1, None)), user_states=[state(U1)])) == {U(U1)}


def test_unexpected_error_is_unknown_unchained(monkeypatch: pytest.MonkeyPatch) -> None:
    """(d) An unexpected exception inside the mapping is ``PermissionUnknown``, unchained."""
    from brain.connectors.jira import access_policy

    def broken(*_: object) -> object:
        raise KeyError("JIRA-CANARY-90")

    for name in ("_map", "_needed"):
        with monkeypatch.context() as patched:
            patched.setattr(access_policy, name, broken)
            run_it = access_policy.map_access if name == "_map" else access_policy.needed
            with pytest.raises(PermissionUnknown) as raised:
                run_it(request(project(group("a"))))
            assert type(raised.value) is PermissionUnknown
            assert raised.value.__cause__ is None
            assert raised.value.__context__ is None
            assert raised.value.__suppress_context__ is False
            assert "JIRA-CANARY" not in repr(raised.value) + str(raised.value)
    weird = replace(request(project(group("a"))), memberships=[object()])  # type: ignore[list-item]
    with pytest.raises(PermissionUnknown) as raised:
        map_access(weird)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
