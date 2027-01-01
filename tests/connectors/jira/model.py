"""A stateful model of the synthetic Jira site of ``server.py`` (M06-7 decision 4).

Synthetic: every key, id, summary, name, user, group and body is invented; hosts are under
``example.test``. A kit step or a test changes this model, never an exchange by hand;
``site.LiveTransport`` serves the present state for each request. The JQL search
filters by ``updated`` at minute precision, read as UTC (the synthetic account's time zone). Asked
at an offset past its end, it answers an empty page with its ``total``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

from brain.testing.fake_fetch import Exchange

from .server import (
    BASE_FIELDS,
    EXPAND,
    ISSUE_FIELDS,
    FakeSite,
    api,
    comment,
    comment_page,
    grant,
    issue,
    project,
    reply,
    search,
    search_page,
    status,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
ROLE = "10100"
ROLE_NAME = "Developers"
LEVEL = "100"
SINCE = re.compile(r'updated >= "([^"]+)"')
IDS = re.compile(r"project in \(([0-9, ]+)\)")


def jira_time(moment: datetime) -> str:
    at = moment.astimezone(UTC)
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}+0000"


@dataclass
class Note:
    """A comment; ``visibility`` is ``(type, name)`` or None."""

    body: str
    updated: datetime
    visibility: tuple[str, str] | None = None


@dataclass
class Ticket:
    project: str
    key: str
    summary: str
    updated: datetime
    level: str | None = None
    description: str = "JIRA-CANARY-10 description"
    parent: str | None = None
    link: str | None = None
    comments: dict[str, Note] = field(default_factory=dict)
    aliases: list[str] = field(default_factory=list)


@dataclass
class Space:
    """A project: ``browse`` holders and the actors of the one role."""

    key: str
    groups: list[str] = field(default_factory=list)
    users: list[str] = field(default_factory=list)
    role_groups: list[str] = field(default_factory=list)
    role_users: list[str] = field(default_factory=list)
    anyone: bool = False
    by_role: bool = True


@dataclass
class Model:
    configured: tuple[str, ...] = ("ALPHA", "BETA")
    stamp: Callable[[], datetime] = lambda: T0
    projects: dict[str, Space] = field(default_factory=dict)
    issues: dict[str, Ticket] = field(default_factory=dict)
    members: dict[str, list[str]] = field(default_factory=dict)
    active: dict[str, bool] = field(default_factory=dict)
    level_groups: list[str] = field(default_factory=list)
    level_users: list[str] = field(default_factory=list)
    cut: dict[str, list[str]] = field(default_factory=dict)  # group -> the keys still listed
    no_scheme: set[str] = field(default_factory=set)  # project ids whose scheme answers 404
    denied: set[str] = field(default_factory=set)
    deleted: dict[str, str] = field(default_factory=dict)  # issue id -> its last key
    over_bound: set[str] = field(default_factory=set)

    # --- changes to the site --------------------------------------------------------------------

    def add(
        self,
        ident: str,
        pid: str,
        key: str,
        notes: Sequence[str] = (),
        summary: str = "",
        **more: Any,
    ) -> Ticket:
        made = Ticket(pid, key, summary or f"JIRA-CANARY-4 summary {ident}", self.stamp(), **more)
        for note in notes:
            made.comments[note] = Note(f"JIRA-CANARY-7 comment {note}", self.stamp())
        self.issues[ident] = made
        return made

    def edit(self, ident: str, *, comments: bool = True) -> None:
        """A new summary and, with ``comments``, new comment bodies, all stamped now."""
        ticket = self.issues[ident]
        ticket.summary += " edited"
        ticket.updated = self.stamp()
        if comments:
            for note in ticket.comments.values():
                note.body += " edited"
                note.updated = ticket.updated

    def secure(self, ident: str, level: str | None) -> None:
        self.issues[ident].level = level
        self.edit(ident)

    def restrict(self, ident: str, note: str, visibility: tuple[str, str] | None) -> None:
        ticket = self.issues[ident]
        ticket.comments[note].visibility = visibility
        ticket.updated = ticket.comments[note].updated = self.stamp()

    def move(self, ident: str, pid: str, key: str, *, stamp: bool = True) -> None:
        ticket = self.issues[ident]
        ticket.aliases.append(ticket.key)
        ticket.project, ticket.key = pid, key
        if stamp:
            self.edit(ident)

    def delete(self, ident: str) -> None:
        self.deleted[ident] = self.issues.pop(ident).key

    def rename_group(self, old: str, new: str) -> None:
        self.members[new] = self.members.pop(old)
        lists = [self.level_groups]
        for space in self.projects.values():
            lists += [space.groups, space.role_groups]
        for names in lists:
            names[:] = [new if name == old else name for name in names]
        for ticket in self.issues.values():
            for note in ticket.comments.values():
                if note.visibility == ("group", old):
                    note.visibility = ("group", new)

    # --- the site as served ---------------------------------------------------------------------

    def body(self, ident: str) -> Any:
        ticket = self.issues[ident]
        fields: dict[str, Any] = {
            "project": {"id": ticket.project, "key": self.projects[ticket.project].key},
            "summary": ticket.summary,
            "updated": jira_time(ticket.updated),
            "description": ticket.description,
            "security": None if ticket.level is None else {"id": ticket.level},
        }
        if ticket.parent is not None:
            fields["parent"] = {"id": ticket.parent}
        if ticket.link is not None:
            link = {"type": {"name": "Blocks"}, "outwardIssue": {"id": ticket.link}}
            fields["issuelinks"] = [link]
        made = issue(ident, ticket.key, ticket.project, **fields)
        made["fields"]["project"] = fields["project"]
        return made

    def note(self, ident: str, note: str) -> Any:
        found = self.issues[ident].comments[note]
        stamp = jira_time(found.updated)
        more: dict[str, Any] = {"body": found.body, "updated": stamp}
        if found.visibility is not None:
            more["visibility"] = {"type": found.visibility[0], "value": found.visibility[1]}
        return comment(note, **more)

    def _grants(self, space: Space) -> list[Any]:
        found = [grant({"type": "group", "parameter": name}) for name in space.groups]
        if space.by_role:
            found.append(grant({"type": "projectRole", "parameter": ROLE}))
        if space.anyone:
            found.append(grant({"type": "anyone"}))
        for key in space.users:
            expanded = {"key": key, "name": f"name-{key}", "active": True}
            found.append(grant({"type": "user", "parameter": key, "user": expanded}))
        return found

    def _role(self, space: Space) -> Any:
        actors = [{"type": "atlassian-group-role-actor", "name": g} for g in space.role_groups]
        actors += [{"type": "atlassian-user-role-actor", "name": u} for u in space.role_users]
        return {"id": int(ROLE), "name": ROLE_NAME, "actors": actors}

    def _changes(self, url: str) -> list[Exchange]:
        jql = parse_qs(urlsplit(url).query).get("jql", [""])[0]
        asked = IDS.search(jql)
        if asked is None:
            return []
        since = SINCE.search(jql)
        floor = None
        if since is not None:
            floor = datetime.strptime(since[1], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
        pids = {p.strip() for p in asked[1].split(",")}
        mine = sorted(
            (
                (t.updated, t.key, ident)
                for ident, t in self.issues.items()
                if t.project in pids and (floor is None or t.updated >= floor)
            ),
        )
        found = search(jql, [self.body(ident) for _, _, ident in mine])
        start = int(parse_qs(urlsplit(url).query).get("startAt", ["0"])[0])
        if start and start >= len(mine):  # past the end, as Jira answers it (M06-25)
            found.append(search_page(jql, start, [], len(mine)))
        return found

    def _failing(self) -> list[Exchange]:
        found = []
        for pid in self.no_scheme:
            url = api("project", pid, "permissionscheme", query=[("expand", EXPAND)])
            found.append(status(url, 404))
        gone = [(ident, key, 404) for ident, key in self.deleted.items()]
        gone += [(ident, self.issues[ident].key, 403) for ident in self.denied]
        for ident, key, code in gone:
            for name in (ident, key):
                for fields in (ISSUE_FIELDS, ",".join(BASE_FIELDS.split(","))):
                    found.append(status(api("issue", name, query=[("fields", fields)]), code))
        for ident in self.over_bound:
            first = [self.note(ident, note) for note in list(self.issues[ident].comments)[:1]]
            found.append(comment_page(ident, 0, first, total=10_001))
        for name, keys in self.cut.items():
            values: list[dict[str, str]] = [{"name": "no-key"}, *({"key": k} for k in keys)]
            query = [("groupname", name), ("includeInactiveUsers", "false")]
            query += [("startAt", "0"), ("maxResults", "50")]
            body = {"startAt": 0, "maxResults": 50, "isLast": True, "values": values}
            found.append(reply(api("group", "member", query=query), body))
        return found

    def _aliases(self) -> list[Exchange]:
        """An old key of a moved issue still answers, as in Jira."""
        found = []
        for ident, ticket in self.issues.items():
            body = self.body(ident)
            for old in ticket.aliases:
                if old == ticket.key:
                    continue
                for fields in (ISSUE_FIELDS, BASE_FIELDS):
                    wanted = fields.split(",")
                    shown = {k: v for k, v in body["fields"].items() if k in wanted}
                    url = api("issue", old, query=[("fields", fields)])
                    found.append(reply(url, {**body, "fields": shown}))
        return found

    def exchanges(self, url: str = "") -> list[Exchange]:
        projects = [project(pid, space.key) for pid, space in self.projects.items()]
        users = {
            key: {"key": key, "name": f"name-{key}", "active": on}
            for key, on in self.active.items()
        }
        site = FakeSite(
            projects=projects,
            issues=[self.body(ident) for ident in self.issues],
            comments={
                ident: [self.note(ident, note) for note in ticket.comments]
                for ident, ticket in self.issues.items()
            },
            grants={pid: self._grants(space) for pid, space in self.projects.items()},
            levels={pid: [LEVEL] for pid in self.projects},
            roles={(pid, ROLE): self._role(space) for pid, space in self.projects.items()},
            role_list=[{"id": int(ROLE), "name": ROLE_NAME}],
            groups={
                name: [{"key": k} for k in keys if self.active.get(k, False)]
                for name, keys in self.members.items()
            },
            users=users,
            extra=[*self._failing(), *self._changes(url), *self._aliases()],
        )
        return site.exchanges()
