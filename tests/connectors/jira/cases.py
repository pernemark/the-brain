# mypy: disable-error-code="arg-type,list-item,type-var"
"""Synthetic inputs that must raise, shared by the M06-5 tests (criteria 2, 3, 7, 8, 9 and 14).

Synthetic: invented names, hosts under ``example.test``. Every function takes a ``tag`` that is put
into every name, key, role name, field id, project id, issue id, comment id and base-URL path, so
the canary test can look for it in errors and representations.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo

from tests.connectors.jira.builders import (
    actors,
    at,
    by_name,
    comment,
    grants,
    group,
    group_vis,
    issue,
    level,
    membership,
    project,
    ref,
    request,
    role,
    role_vis,
    site,
    state,
    user,
)

from brain.connectors.jira import (
    MAX_LISTING,
    AccessRequest,
    FieldValue,
    Holder,
    RoleRef,
    instance_key,
)

Case = tuple[str, object]


class Text(str):
    """A ``str`` subclass: refused where the model wants exactly ``str``."""


class B(int):
    """An ``int`` subclass given where ``bool`` is expected."""


class OddZone(tzinfo):
    """A ``tzinfo`` that is neither ``timezone`` nor ``ZoneInfo``."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "odd"


class Ids:
    """The tagged ids of one family of cases."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.instance = instance_key(f"https://jira.example.test/{tag}")
        self.project = f"p{tag}"
        self.issue = f"i{tag}"
        self.comment = f"c{tag}"
        self.group = f"g{tag}".lower()
        self.user = f"u{tag}"
        self.role = f"r{tag}"
        self.level = f"l{tag}"
        self.field = f"customfield_{tag}"

    def project_value(self, **kwargs: object) -> object:
        kwargs.setdefault("ident", self.project)
        kwargs.setdefault("levels", [self.level])
        kwargs.setdefault("roles", [RoleRef(self.role, f"name{self.tag}")])
        return project(group(self.group), user(self.user), role(self.role), **kwargs)

    def base(self, kind: str = "comment", **kwargs: object) -> AccessRequest:
        kwargs.setdefault("project_value", self.project_value())
        if kind != "project":
            kwargs.setdefault("issue_value", issue(project_id=self.project, ident=self.issue))
        if kind == "comment":
            kwargs.setdefault("comment_value", comment(issue_id=self.issue, ident=self.comment))
        kwargs.setdefault(
            "roles", [actors(self.role, [ref(self.user)], [self.group], project_id=self.project)]
        )
        kwargs.setdefault("memberships", [membership(self.group, [self.user])])
        kwargs.setdefault("user_states", [state(self.user)])
        return request(kind=kind, instance=self.instance, **kwargs)


def malformed(tag: str = "x") -> list[Case]:
    """Inputs of criterion 2: each raises :class:`PermissionUnknown`."""
    ids = Ids(tag)
    good = ids.base()
    later = datetime.now(UTC) + timedelta(days=1)
    return [
        ("input not AccessRequest", {"instance": ids.instance}),
        ("instance not str", replace(good, instance=5)),
        ("instance with slash", replace(good, instance=f"a/{tag}")),
        ("kind other", replace(good, kind=f"attachment{tag}")),
        ("kind str subclass", replace(good, kind=Text("comment"))),
        ("issue without its project", replace(good, project=None)),
        ("comment without its issue", replace(good, issue=None)),
        ("comment kind without comment", replace(good, comment=None)),
        ("project kind with an issue", replace(good, kind="project", comment=None)),
        (
            "project type str subclass",
            replace(good, project=ids.project_value(kind=Text("software"))),
        ),
        ("archived flag bool subclass", replace(good, project=ids.project_value(archived=B(0)))),
        ("issue archived not bool", replace(good, issue=replace(good.issue, archived=None))),
        ("project id not str", replace(good, project=ids.project_value(ident=10))),
        ("site not Site", replace(good, site=True)),
        ("site flag bool subclass", replace(good, site=site(B(1)))),
        ("naive time", replace(good, site=site(read_at=datetime(2026, 1, 1)))),
        ("foreign zone", replace(good, site=site(read_at=datetime(2026, 1, 1, tzinfo=OddZone())))),
        ("future time", replace(good, site=site(read_at=later))),
        ("future issue time", replace(good, issue=replace(good.issue, read_at=later))),
        ("time not datetime", replace(good, site=site(read_at="2026-01-01"))),
        (
            "holders a set",
            replace(
                good, project=project(grants_value=replace(grants(), holders={group(ids.group)}))
            ),
        ),
        ("holder not Holder", replace(good, project=project(grants_value=grants(ids.group)))),
        ("holder type not str", replace(good, project=project(Holder(None, ids.group)))),
        ("group holder not folded", replace(good, project=project(group(f"G{tag}")))),
        (
            "user ref unknown kind",
            replace(
                good, project=project(Holder("user", None, replace(ref(ids.user), by=f"id{tag}")))
            ),
        ),
        ("user ref active bool subclass", replace(good, project=project(user(ids.user, B(1))))),
        ("duplicate role id", replace(good, roles=[actors(ids.role, project_id=ids.project)] * 2)),
        (
            "role actors of another project",
            replace(good, roles=[actors(ids.role, project_id=f"other{tag}")]),
        ),
        ("role actors not RoleActors", replace(good, roles=[ids.role])),
        (
            "role actor group not folded",
            replace(good, roles=[actors(ids.role, groups=[f"G{tag}"], project_id=ids.project)]),
        ),
        (
            "unrecognised count negative",
            replace(good, roles=[actors(ids.role, unrecognised=-1, project_id=ids.project)]),
        ),
        (
            "membership not lower-cased",
            replace(good, memberships=[membership(f"G{tag}", [ids.user])]),
        ),
        ("membership twice", replace(good, memberships=[membership(ids.group, [])] * 2)),
        ("membership member not str", replace(good, memberships=[membership(ids.group, [5])])),
        ("user state twice", replace(good, user_states=[state(ids.user)] * 2)),
        ("user state active bool subclass", replace(good, user_states=[state(ids.user, B(1))])),
        (
            "field twice",
            replace(
                good,
                issue=issue(
                    project_id=ids.project, ident=ids.issue, fields=[FieldValue(ids.field)] * 2
                ),
            ),
        ),
        (
            "field group not folded",
            replace(
                good,
                issue=issue(
                    project_id=ids.project,
                    ident=ids.issue,
                    fields=[FieldValue(ids.field, (), (f"G{tag}",))],
                ),
            ),
        ),
        (
            "reporter not a reference",
            replace(
                good, issue=issue(project_id=ids.project, ident=ids.issue, reporter_ref=ids.user)
            ),
        ),
        ("security level not SecurityLevel", replace(good, security_level=ids.level)),
        (
            "security not str",
            replace(good, issue=issue(5, project_id=ids.project, ident=ids.issue)),
        ),
        (
            "visibility of unknown type",
            replace(good, comment=comment(ids.group, issue_id=ids.issue)),
        ),
        (
            "group visibility not folded",
            replace(good, comment=comment(group_vis(f"G{tag}"), issue_id=ids.issue)),
        ),
        (
            "role visibility with id and name",
            replace(good, comment=comment(role_vis(ids.role, ids.role), issue_id=ids.issue)),
        ),
        (
            "role visibility with neither",
            replace(good, comment=comment(role_vis(), issue_id=ids.issue)),
        ),
        (
            "roles listing entry not RoleRef",
            replace(good, project=ids.project_value(roles=[ids.role])),
        ),
        (
            "listing over the bound",
            replace(good, memberships=[membership(ids.group, [ids.user] * (MAX_LISTING + 1))]),
        ),
        (
            "lookup time not datetime",
            replace(
                good, project=project(Holder("user", None, replace(by_name(ids.user), read_at=5)))
            ),
        ),
    ]


def unmapped(tag: str = "x") -> list[Case]:
    """Inputs of criterion 3 (decision 10): each raises :class:`PermissionUnknown`."""
    ids = Ids(tag)
    good = ids.base()
    return [
        ("service desk project", replace(good, project=ids.project_value(kind="service_desk"))),
        ("invented project type", replace(good, project=ids.project_value(kind=f"kind{tag}"))),
        ("archived project", replace(good, project=ids.project_value(archived=True))),
        (
            "archived issue",
            replace(good, kind="issue", comment=None, issue=replace(good.issue, archived=True)),
        ),
        ("archived issue of a comment", replace(good, issue=replace(good.issue, archived=True))),
        (
            "issue of another project",
            replace(
                good, kind="issue", comment=None, issue=replace(good.issue, project_id=f"q{tag}")
            ),
        ),
        (
            "comment of another issue",
            replace(good, comment=replace(good.comment, issue_id=f"j{tag}")),
        ),
    ]


def unknown_states(tag: str = "x") -> list[Case]:
    """Inputs of criterion 8: each raises :class:`PermissionUnknown`."""
    ids = Ids(tag)
    good = ids.base()
    secured = replace(good, issue=replace(good.issue, security=ids.level))
    big = [group(f"g{tag}{n}") for n in range(MAX_LISTING + 1)]
    return [
        ("browse absent", replace(good, project=ids.project_value(grants_value=None))),
        (
            "browse incomplete and empty",
            replace(good, project=ids.project_value(grants_value=grants(complete=False))),
        ),
        (
            "browse over the bound",
            replace(good, project=ids.project_value(grants_value=grants(*big))),
        ),
        ("security state absent", replace(good, issue=replace(good.issue, security=None))),
        (
            "level ids unknown",
            replace(
                secured,
                project=ids.project_value(levels=None),
                security_level=level(ids.level, group(ids.group)),
            ),
        ),
        (
            "level not in the project",
            replace(
                secured,
                project=ids.project_value(levels=[f"m{tag}"]),
                security_level=level(ids.level, group(ids.group)),
            ),
        ),
        ("level holders absent", secured),
        (
            "level holders of another level",
            replace(secured, security_level=level(f"m{tag}", group(ids.group))),
        ),
        (
            "level incomplete and empty",
            replace(secured, security_level=level(ids.level, complete=False)),
        ),
        ("visibility absent", replace(good, comment=replace(good.comment, visibility=None))),
        (
            "visibility of unknown type",
            replace(good, comment=replace(good.comment, visibility=ids.role)),
        ),
        ("too many principals", too_many(tag)),
    ]


def too_many(tag: str = "x", count: int = 10_001) -> AccessRequest:
    """A project whose browse grants name ``count`` groups: ``count`` principals."""
    holders = [group(f"g{tag}{n}") for n in range(count)]
    return request(project(*holders), instance=Ids(tag).instance)


def raising(tag: str = "x") -> list[Case]:
    """Every input of criteria 2, 3 and 8 that raises."""
    return malformed(tag) + unmapped(tag) + unknown_states(tag)


def payloads(tag: str = "x") -> list[Case]:
    """Payloads of criterion 9 that raise, for ``parse_browse_grants`` (``scheme``),
    ``parse_role_actors`` (``role``) and ``parse_comment_visibility`` (``comment``)."""
    holder = {"type": "group", "parameter": f"g{tag}"}
    return [
        ("scheme not a dict", ["scheme", [holder]]),
        ("scheme without permissions", ["scheme", {"id": 1, "name": f"s{tag}"}]),
        ("permissions not a list", ["scheme", {"permissions": {"holder": holder}}]),
        ("grant not a dict", ["scheme", {"permissions": [f"g{tag}"]}]),
        ("grant without holder", ["scheme", {"permissions": [{"permission": "BROWSE_PROJECTS"}]}]),
        ("grant without permission", ["scheme", {"permissions": [{"holder": holder}]}]),
        ("permission not str", ["scheme", {"permissions": [{"holder": holder, "permission": 5}]}]),
        (
            "holder not a dict",
            ["scheme", {"permissions": [{"holder": f"g{tag}", "permission": "BROWSE_PROJECTS"}]}],
        ),
        (
            "holder type not str",
            [
                "scheme",
                {
                    "permissions": [
                        {
                            "holder": {"type": 5, "parameter": f"g{tag}"},
                            "permission": "BROWSE_PROJECTS",
                        }
                    ]
                },
            ],
        ),
        (
            "holder parameter not str",
            [
                "scheme",
                {
                    "permissions": [
                        {
                            "holder": {"type": "group", "parameter": [f"g{tag}"]},
                            "permission": "BROWSE_PROJECTS",
                        }
                    ]
                },
            ],
        ),
        (
            "user object not a dict",
            [
                "scheme",
                {
                    "permissions": [
                        {
                            "holder": {"type": "user", "user": f"u{tag}"},
                            "permission": "BROWSE_PROJECTS",
                        }
                    ]
                },
            ],
        ),
        ("role not a dict", ["role", [f"r{tag}"]]),
        ("role without id", ["role", {"name": f"r{tag}", "actors": []}]),
        ("role id not int", ["role", {"id": f"r{tag}", "name": f"r{tag}", "actors": []}]),
        ("role without actors", ["role", {"id": 1, "name": f"r{tag}"}]),
        ("actor type not str", ["role", {"id": 1, "actors": [{"type": None, "name": f"g{tag}"}]}]),
        (
            "group actor name not str",
            ["role", {"id": 1, "actors": [{"type": "atlassian-group-role-actor", "name": 5}]}],
        ),
        ("comment not a dict", ["comment", [f"c{tag}"]]),
        ("visibility not a dict", ["comment", {"id": f"c{tag}", "visibility": f"g{tag}"}]),
        ("visibility null", ["comment", {"id": f"c{tag}", "visibility": None}]),
        (
            "visibility of unknown type",
            ["comment", {"visibility": {"type": f"user{tag}", "value": f"u{tag}"}}],
        ),
        ("visibility without value", ["comment", {"visibility": {"type": "group"}}]),
        (
            "visibility with an unknown key",
            ["comment", {"visibility": {"type": "group", "value": f"g{tag}", f"k{tag}": 1}}],
        ),
    ]


def returning(tag: str = "x") -> list[Case]:
    """Inputs that return evidence, each with every tagged text in it."""
    ids = Ids(tag)
    good = ids.base()
    return [
        ("comment", good),
        ("issue", replace(good, kind="issue", comment=None)),
        ("project", replace(good, kind="project", comment=None, issue=None)),
        (
            "role visibility by name",
            replace(good, comment=replace(good.comment, visibility=role_vis(name=f"name{tag}"))),
        ),
        (
            "group visibility",
            replace(good, comment=replace(good.comment, visibility=group_vis(ids.group))),
        ),
        (
            "secured",
            replace(
                good,
                issue=replace(good.issue, security=ids.level),
                security_level=level(
                    ids.level, group(ids.group), Holder(f"odd{tag}", f"x{tag}"), complete=False
                ),
            ),
        ),
        (
            "unknown everything",
            replace(
                good,
                project=project(
                    Holder(f"odd{tag}"),
                    user(None),
                    user(ids.user, None),
                    role(f"r{tag}x"),
                    group(f"x{tag}".lower()),
                    ident=ids.project,
                    read_at=at(1),
                ),
                memberships=[],
                user_states=[],
            ),
        ),
    ]
