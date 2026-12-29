"""The Jira Cloud permission mapping (M06-11 criteria 2 to 7).

Synthetic: hand-written inputs with made-up ids and ``.test`` hosts; nothing is recorded from a
site.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo

import pytest

from brain.connectors.jiracloud import (
    MAX_LISTING,
    MAX_PRINCIPALS,
    NO_SECURITY,
    REASONS,
    AccessRequest,
    FieldValue,
    Holder,
    RoleRef,
    map_access,
    needed,
)
from brain.core.connector_api import (
    PermissionEvidence,
    PermissionUnknown,
    Principal,
    check_namespaces,
)
from brain.testing.connector_contract_evidence import check_evidence
from tests.connectors.jiracloud.builders import (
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
    bare,
    comment,
    got,
    grants,
    group,
    group_field,
    group_vis,
    issue,
    lead,
    level,
    membership,
    principals,
    project,
    ref,
    reporter,
    request,
    role,
    role_vis,
    state,
    user,
    user_field,
)

U1, U2, U3 = "synthetic-1", "synthetic-2", "synthetic-3"


def reasons(value: AccessRequest) -> dict[str, int]:
    found = dict(map_access(value).reasons)
    assert set(found) <= REASONS
    return found


def secured(*browse: Holder, holders: tuple[Holder, ...], **kwargs: object) -> AccessRequest:
    """An issue with security level ``L1`` whose members are ``holders``."""
    kwargs.setdefault("issue_value", issue("L1"))
    return request(
        project(*browse, levels=["L1"]),
        security_level=level("L1", *holders),
        **kwargs,  # type: ignore[arg-type]
    )


# --- criterion 2: exact input -------------------------------------------------------------------


class Text(str):
    """A ``str`` subclass."""


class B(int):
    """An ``int`` subclass given where ``bool`` is expected."""


class OddZone(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "odd"


def malformed() -> list[tuple[str, object]]:
    good = request(
        project(group("g1"), role("r1"), roles=[RoleRef("r1", "Developers")]),
        kind="comment",
        roles=[actors("r1", [ref(U1)])],
        memberships=[membership("g1", [U1])],
        user_states=[state(U1)],
    )
    assert good.comment is not None
    assert good.issue is not None
    later = datetime.now(UTC) + timedelta(days=1)
    base = good.project
    return [
        ("input not AccessRequest", {"instance": INSTANCE}),
        ("instance not str", replace(good, instance=5)),  # type: ignore[arg-type]
        ("instance with slash", replace(good, instance="a/b")),
        ("kind other", replace(good, kind="attachment")),
        ("kind str subclass", replace(good, kind=Text("comment"))),
        ("issue without its project", replace(good, project=None)),  # type: ignore[arg-type]
        ("comment without its issue", replace(good, issue=None)),
        ("comment kind without comment", replace(good, comment=None)),
        ("project kind with an issue", replace(good, kind="project", comment=None)),
        ("project type str subclass", replace(good, project=replace(base, type=Text("software")))),
        ("style str subclass", replace(good, project=replace(base, style=Text("classic")))),
        ("flag int subclass", replace(good, project=replace(base, archived=B(0)))),  # type: ignore[arg-type]
        ("flag int", replace(good, issue=replace(good.issue, archived=0))),  # type: ignore[arg-type]
        ("roles a set", replace(good, roles=set())),  # type: ignore[arg-type]
        ("duplicate role", replace(good, roles=[actors("r1"), actors("r1")])),
        ("role of another project", replace(good, roles=[actors("r1", project_id="9")])),
        ("two listings", replace(good, memberships=[membership("g1"), membership("g1")])),
        ("two states", replace(good, user_states=[state(U1), state(U1)])),
        ("state str subclass", replace(good, user_states=[state(U1, True, Text("atlassian"))])),
        ("naive time", replace(good, project=replace(base, read_at=datetime(2026, 1, 1)))),
        ("future time", replace(good, project=replace(base, read_at=later))),
        (
            "foreign zone",
            replace(
                good, issue=replace(good.issue, read_at=datetime(2026, 1, 1, tzinfo=OddZone()))
            ),
        ),
        ("holder of another class", replace(good, project=project(grants_value=grants("x")))),  # type: ignore[arg-type]
    ]


@pytest.mark.parametrize(("label", "value"), malformed(), ids=[c[0] for c in malformed()])
def test_malformed_input_is_unknown(label: str, value: AccessRequest) -> None:
    for run in (map_access, needed):
        with pytest.raises(PermissionUnknown) as failure:
            run(value)
        assert failure.value.__cause__ is None
        assert failure.value.__context__ is None


def test_group_ids_are_never_folded() -> None:
    """Ids are compared as written (decision 2): a listing under another case covers nothing."""
    value = secured(group("Gid"), holders=(user(U1),), memberships=[membership("gid", [U1])])
    assert got(value) == set()
    assert got(
        secured(group("Gid"), holders=(user(U1),), memberships=[membership("Gid", [U1])])
    ) == {U(U1)}


# --- criterion 3: what is not mapped ------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"style": "next-gen"},
        {"style": "unknown-word"},
        {"style": ""},
        {"style": None},
        {"kind": "service_desk"},
        {"kind": "product_discovery"},
        {"kind": "unknown-word"},
        {"kind": None},
        {"archived": True},
    ],
)
def test_unmapped_projects_are_unknown(change: dict[str, object]) -> None:
    for kind in ("project", "issue", "comment"):
        value = request(project(group("g"), **change), kind=kind)  # type: ignore[arg-type]
        with pytest.raises(PermissionUnknown):
            map_access(value)


def test_company_managed_software_and_business_are_mapped() -> None:
    for kind in ("software", "business"):
        assert got(request(project(group("g"), kind=kind), kind="comment")) == {G("g")}


def test_archived_issue_and_mismatched_ids_are_unknown() -> None:
    base = project(group("g"))
    for value in (
        request(base, issue_value=issue(archived=True)),
        request(base, issue_value=issue(project_id="1")),
        request(base, comment_value=comment(issue_id="1")),
    ):
        with pytest.raises(PermissionUnknown):
            map_access(value)


# --- criterion 4: levels ------------------------------------------------------------------------


def test_browse_alone() -> None:
    browse = project(group("dev"), user(U1), app("app-key"))
    for kind in ("project", "issue", "comment"):
        assert got(request(browse, kind=kind)) == {G("dev"), U(U1), A("app-key")}
    assert got(request(project(group("dev"), authenticated()))) == {AUTH}


def test_security_level_intersects_browse() -> None:
    value = secured(group("a"), group("b"), holders=(group("b"),))
    assert got(value) == {G("b")}
    assert reasons(value) == {"membership_unknown": 1}


def test_comment_visibility_intersects_issue() -> None:
    names = [RoleRef("r1", "Developers")]
    roles = [actors("r1", [], ["b"])]
    for visibility in (group_vis("b"), role_vis("r1"), role_vis(name="Developers")):
        browse = project(group("a"), group("b"), roles=names)
        value = request(browse, comment_value=comment(visibility), roles=roles)
        assert got(value) == {G("b")}


def test_all_three_levels_together() -> None:
    value = secured(
        group("a"),
        group("b"),
        group("c"),
        holders=(group("b"), group("c")),
        comment_value=comment(group_vis("c")),
    )
    assert got(value) == {G("c")}


@pytest.mark.parametrize("where", ["browse", "security", "visibility"])
def test_each_level_alone_narrows(where: str) -> None:
    everyone = authenticated()
    browse = group("x") if where == "browse" else everyone
    holders = group("x") if where == "security" else everyone
    visibility = group_vis("x") if where == "visibility" else None
    kwargs: dict[str, object] = {}
    if visibility is not None:
        kwargs["comment_value"] = comment(visibility)
    assert got(secured(browse, holders=(holders,), **kwargs)) == {G("x")}


def test_every_kind_of_holder() -> None:
    fields = [FieldValue("f1", [ref(U2)]), FieldValue("f2", groups=["g2"])]
    the_issue = issue(reporter_ref=ref(U1), assignee_ref=ref(U3), fields=fields)
    roles = [actors("r1", [ref("role-user")], ["role-group"])]
    browse = project(
        group("g1"),
        role("r1"),
        user("u0"),
        reporter(),
        assignee(),
        lead(),
        user_field("f1"),
        group_field("f2"),
        lead_ref=ref("boss"),
    )
    value = request(browse, issue_value=the_issue, roles=roles)
    assert got(value) == {
        G("g1"),
        G("g2"),
        G("role-group"),
        *map(U, ("u0", U1, U2, U3, "role-user", "boss")),
    }
    assert map_access(value).exact


def test_issue_context_on_a_project_item_and_not_given() -> None:
    holders = (reporter(), assignee(), user_field("f1"), group_field("f2"))
    on_project = request(project(*holders), kind="project")
    assert got(on_project) == set()
    assert reasons(on_project) == {"issue_context_absent": 4}
    missing = request(project(*holders), issue_value=issue(reporter_ref=None, assignee_ref=None))
    assert got(missing) == set()
    assert reasons(missing) == {"issue_context_unknown": 4}
    empty = request(project(reporter(), assignee()), issue_value=issue())
    assert got(empty) == set()
    assert map_access(empty).exact


@pytest.mark.parametrize(
    "holder",
    [
        Holder("sd.customer.portal.only"),
        Holder("reporterWithCreatePermission"),
        Holder("made-up"),
        Holder("group"),
        Holder("group", ""),
        Holder("applicationRole", ""),
        Holder("projectRole"),
        Holder("group", "g", unusable=True),
        Holder("applicationRole", unusable=True),
        Holder("anyone", unusable=True),
    ],
    ids=range(10),
)
def test_unrecognised_holders_grant_nobody(holder: Holder) -> None:
    value = request(project(holder))
    assert got(value) == set()
    assert reasons(value) == {"holder_unrecognised": 1}


def test_a_level_whose_holders_all_dropped_lets_in_nobody() -> None:
    value = secured(authenticated(), holders=(role("r-unknown"), Holder("made-up")))
    assert got(value) == set()
    visibility = request(project(authenticated()), comment_value=comment(group_vis(None)))
    assert got(visibility) == set()
    assert reasons(visibility) == {"group_unresolved": 1}
    for name, roles in (("Nobody", []), ("Dup", [RoleRef("1", "Dup"), RoleRef("2", "Dup")])):
        value = request(
            project(authenticated(), roles=roles), comment_value=comment(role_vis(name=name))
        )
        assert got(value) == set()
        assert reasons(value) == {"role_unresolved": 1}


def test_an_empty_complete_level_is_nobody() -> None:
    assert got(secured(authenticated(), holders=())) == set()
    assert got(request(project())) == set()


@pytest.mark.parametrize("complete_entries", [(), (group("g"),)], ids=["empty", "entries"])
def test_a_level_list_not_read_to_its_end_raises(complete_entries: tuple[Holder, ...]) -> None:
    value = request(
        project(authenticated(), levels=["L1"]),
        issue_value=issue("L1"),
        security_level=level("L1", *complete_entries, complete=False),
    )
    with pytest.raises(PermissionUnknown):
        map_access(value)


def test_unknown_states_raise() -> None:
    auth = authenticated()
    listed = project(auth, levels=["L1"])
    cases = [
        request(project(grants_value=None)),
        request(project(grants_value=grants(complete=False))),
        request(listed, issue_value=issue(None)),
        request(listed, issue_value=issue("L1")),
        request(listed, issue_value=issue("L2"), security_level=level("L2", auth)),
        request(listed, issue_value=issue("L1"), security_level=level("L9", auth)),
        request(project(auth, levels=None), issue_value=issue("L1"), security_level=level("L1")),
        request(project(auth), comment_value=comment(None)),
    ]
    for value in cases:
        with pytest.raises(PermissionUnknown):
            map_access(value)


def test_a_sub_task_uses_its_own_security() -> None:
    listed = project(authenticated(), levels=["L1"])
    assert got(request(listed, issue_value=issue(NO_SECURITY))) == {AUTH}
    value = request(listed, issue_value=issue("L1"), security_level=level("L1", group("g")))
    assert got(value) == {G("g")}


def test_incomplete_browse_with_entries_is_inexact() -> None:
    value = request(project(grants_value=grants(group("g"), complete=False)))
    assert got(value) == {G("g")}
    assert reasons(value) == {"listing_incomplete": 1}


def test_bounds() -> None:
    groups = [group(f"g{n}") for n in range(MAX_PRINCIPALS)]
    assert len(got(request(project(*groups)))) == MAX_PRINCIPALS
    with pytest.raises(PermissionUnknown):
        map_access(request(project(*groups, group("one-more"))))
    too_long = [group("g")] * (MAX_LISTING + 1)
    with pytest.raises(PermissionUnknown):
        map_access(request(project(*too_long)))


# --- criterion 6: accounts ----------------------------------------------------------------------

NOT_A_PERSON = [
    (True, "app"),
    (True, "customer"),
    (True, "unknown"),
    (True, None),
    (False, "atlassian"),
    (None, "atlassian"),
    (True, "made-up"),
]


def _ways(account: object) -> dict[str, AccessRequest]:
    """Every way that names a user, ``account`` being the reference used."""
    u = U1
    who = account
    fields = [FieldValue("f1", [who])]  # type: ignore[list-item]
    visible = project(user(u, None, None), roles=[RoleRef("r1", "Developers")])
    return {
        "user holder": request(project(Holder("user", None, who))),  # type: ignore[arg-type]
        "role actor": request(project(role("r1")), roles=[actors("r1", [who])]),  # type: ignore[list-item]
        "lead": request(project(lead(), lead_ref=who)),  # type: ignore[arg-type]
        "reporter": request(project(reporter()), issue_value=issue(reporter_ref=who)),  # type: ignore[arg-type]
        "assignee": request(project(assignee()), issue_value=issue(assignee_ref=who)),  # type: ignore[arg-type]
        "field": request(project(user_field("f1")), issue_value=issue(fields=fields)),
        "level member": secured(authenticated(), holders=(Holder("user", None, who),)),  # type: ignore[arg-type]
        "comment role": request(
            visible,
            comment_value=comment(role_vis("r1")),
            roles=[actors("r1", [who])],  # type: ignore[list-item]
        ),
    }


@pytest.mark.parametrize(("active", "kind"), NOT_A_PERSON)
def test_only_an_active_person_is_named(active: bool | None, kind: str | None) -> None:
    for way, value in _ways(ref(U1, active, kind)).items():
        assert got(value) == set(), way
    for way, value in _ways(ref(U1)).items():
        assert got(value) == {U(U1)}, way


@pytest.mark.parametrize(("active", "kind"), NOT_A_PERSON)
def test_state_reads_and_members_judge_the_account(active: bool | None, kind: str | None) -> None:
    named = request(project(user(U1, None, None)), user_states=[state(U1, active, kind)])
    assert got(named) == set()
    through = secured(
        group("g"),
        holders=(user(U1, None, None),),
        memberships=[membership("g", [U1])],
        user_states=[state(U1, active, kind)],
    )
    assert got(through) == set()


def test_a_contradiction_drops_the_account() -> None:
    for other in (state(U1, False), state(U1, True, "app"), state(U1, True, "made-up")):
        value = request(project(user(U1)), user_states=[other])
        assert got(value) == set()


def test_unknown_in_place_of_an_id_names_nobody() -> None:
    holders = (
        user("unknown"),
        group("unknown"),
        app("unknown"),
        user(""),
        user(None),
        role("r1"),
    )
    value = request(project(*holders), roles=[actors("r1", [ref("unknown")], ["unknown"])])
    assert got(value) == set()
    member = secured(
        group("unknown"),
        holders=(user(U1),),
        memberships=[membership("unknown", [U1])],
    )
    assert got(member) == set()


def test_reasons_for_accounts() -> None:
    assert reasons(request(project(user(U1, True, "unknown")))) == {"user_state_unknown": 1}
    assert reasons(request(project(user(U1, True, "app")))) == {}
    assert reasons(request(project(user(U1, False)))) == {}


# --- criterion 7: never public ------------------------------------------------------------------


def test_anyone_is_never_public() -> None:
    assert got(request(project(anyone()), kind="project")) == {AUTH}
    assert got(request(project(anyone()), kind="comment")) == {AUTH}
    assert got(secured(anyone(), holders=(anyone(),), comment_value=comment())) == {AUTH}
    assert got(secured(anyone(), holders=(group("g"),))) == {G("g")}


# --- the result and the needed reads ------------------------------------------------------------


def test_minimised() -> None:
    value = request(
        project(group("g"), user(U1)), memberships=[membership("g", [U1])], user_states=[state(U1)]
    )
    assert got(value) == {G("g")}
    assert got(request(project(group("g"), user(U1), authenticated()))) == {AUTH}
    assert got(secured(app("k"), holders=(group("g"),))) == set()


def test_user_qualifies_through_membership() -> None:
    value = secured(
        group("g"),
        holders=(user(U1, None, None),),
        memberships=[membership("g", [U1, U2])],
        user_states=[state(U1)],
    )
    assert got(value) == {U(U1)}


def test_needed() -> None:
    wanted = needed(secured(group("a"), holders=(group("b"), bare_user(U1))))
    assert (wanted.groups, wanted.users) == (("a", "b"), (U1,))
    wanted = needed(request(project(authenticated(), group("a"))))
    assert (wanted.groups, wanted.users) == ((), ())


def bare_user(ident: str) -> Holder:
    return Holder("user", None, bare(ident))


@pytest.mark.parametrize(
    "oldest", ["project", "browse", "role", "issue", "level", "comment", "group", "state", "ref"]
)
def test_read_at_is_the_oldest_part(oldest: str) -> None:
    when = {name: at(100) for name in ("project", "browse", "role", "issue", "level")}
    when |= {name: at(100) for name in ("comment", "group", "state", "ref")}
    when[oldest] = at(1)
    holder = Holder("user", None, replace(ref(U1), read_at=when["ref"]))
    value = request(
        project(
            grants_value=grants(holder, role("r1"), read_at=when["browse"]),
            levels=["L1"],
            read_at=when["project"],
        ),
        issue_value=issue("L1", read_at=when["issue"]),
        security_level=level("L1", authenticated(), read_at=when["level"]),
        comment_value=comment(read_at=when["comment"]),
        roles=[actors("r1", read_at=when["role"])],
        memberships=[membership("g", read_at=when["group"])],
        user_states=[state(U1, read_at=when["state"])],
    )
    assert map_access(value).evidence.read_at == at(1)


def test_result_types_and_namespaces() -> None:
    value = request(project(group("g"), user(U1), app("k")))
    result = map_access(value)
    assert type(result.evidence) is PermissionEvidence
    assert type(result.exact) is bool
    assert type(result.evidence.principals) is frozenset
    assert all(type(p) is Principal for p in result.evidence.principals)
    check_evidence(result.evidence, "sample", frozenset({"jiracloud"}), None, denied=False)


def test_ids_cannot_spoof_another_namespace() -> None:
    odd = ["jira:group/x", "public", "x/authenticated", "a\npublic", "a,jiracloud:group/h/x"]
    value = request(project(*map(group, odd), *map(user, odd), *map(app, odd)))
    result = map_access(value)
    check_namespaces(result.evidence, frozenset({"jiracloud"}))
    assert {p.kind for p in result.evidence.principals} == {"user", "group", "app"}
    assert len(principals(result)) == 3 * len(odd)


def test_no_text_in_errors_or_representations() -> None:
    canary = "CANARY-7"
    value = request(
        project(group(canary), user(canary), roles=[RoleRef(canary, canary)], ident=canary),
        issue_value=issue(canary, project_id=canary, ident=canary),
        comment_value=comment(role_vis(name=canary), issue_id=canary, ident=canary),
    )
    for item in (value, value.project, value.issue, value.comment, value.project.browse):
        assert canary not in repr(item)
        assert canary not in str(item)
    with pytest.raises(PermissionUnknown) as failure:
        map_access(value)
    assert canary not in str(failure.value) + repr(failure.value)
    result = map_access(request(project(group(canary))))
    assert canary not in repr(result) + str(result)


def test_an_unexpected_error_is_unknown_and_unchained(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args: object) -> None:
        raise RuntimeError("CANARY-8")

    monkeypatch.setattr("brain.connectors.jiracloud.access_policy._levels", broken)
    with pytest.raises(PermissionUnknown) as failure:
        map_access(request(project()))
    assert "CANARY" not in str(failure.value)
    assert failure.value.__context__ is None
