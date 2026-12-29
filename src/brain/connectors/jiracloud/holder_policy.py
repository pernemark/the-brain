"""Resolution of Jira Cloud permission holders to the members of one level (M06-11). Pure.

A level's members are markers (``anyone``, ``authenticated``: every user with access to Jira),
application keys, group ids and account ids. Each holder resolves by its ``value``, never by its
``parameter``:

- ``anyone``; ``applicationRole`` without a value (authenticated) or with one (that application);
- ``group`` by group id; ``user`` by account id;
- ``projectRole`` with a role id: the actors of that role in this project, expanded;
- ``reporter``, ``assignee``, ``userCustomField``, ``groupCustomField``: issue context, which a
  ``project`` item does not have (``issue_context_absent``); not given is ``issue_context_unknown``,
  explicitly empty contributes nobody and is exact;
- ``projectLead``: the project's lead;
- anything else (``sd.customer.portal.only`` among them), a holder without the value its type
  needs and a holder the parser found unusable: nobody (``holder_unrecognised``).

``anyone`` never means ``public``: nothing documented says that a site lets anonymous visitors in,
so it counts as every account with access to Jira (decision 4). A holder that cannot be resolved
contributes nobody and adds a reason; the level stays.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from brain.connectors.jiracloud.access_check import Checked
from brain.connectors.jiracloud.access_walk import CheckedHolder, People, Slot
from brain.connectors.jiracloud.value_check import usable

# The closed set of reasons a result is inexact.
USER_STATE_UNKNOWN = "user_state_unknown"
USER_UNRESOLVED = "user_unresolved"
MEMBERSHIP_UNKNOWN = "membership_unknown"
LISTING_INCOMPLETE = "listing_incomplete"
ROLE_UNKNOWN = "role_unknown"
ROLE_UNRESOLVED = "role_unresolved"
GROUP_UNRESOLVED = "group_unresolved"
ISSUE_CONTEXT_ABSENT = "issue_context_absent"
ISSUE_CONTEXT_UNKNOWN = "issue_context_unknown"
HOLDER_UNRECOGNISED = "holder_unrecognised"
ID_UNREPRESENTABLE = "id_unrepresentable"
REASONS = frozenset(
    {
        USER_STATE_UNKNOWN,
        USER_UNRESOLVED,
        MEMBERSHIP_UNKNOWN,
        LISTING_INCOMPLETE,
        ROLE_UNKNOWN,
        ROLE_UNRESOLVED,
        GROUP_UNRESOLVED,
        ISSUE_CONTEXT_ABSENT,
        ISSUE_CONTEXT_UNKNOWN,
        HOLDER_UNRECOGNISED,
        ID_UNREPRESENTABLE,
    }
)

ISSUE_CONTEXT = ("reporter", "assignee", "userCustomField", "groupCustomField")


@dataclass(repr=False)
class Members:
    """The members of one level."""

    anyone: bool = False
    authenticated: bool = False
    apps: set[str] = field(default_factory=set)
    groups: set[str] = field(default_factory=set)
    users: set[str] = field(default_factory=set)

    @property
    def everyone(self) -> bool:
        """Every account with access to Jira is in the level (``anyone`` counts as no more)."""
        return self.anyone or self.authenticated

    def __repr__(self) -> str:
        return f"<Members {len(self.groups)} groups {len(self.users)} users>"


def _user(members: Members, ident: str | None, reasons: Counter[str]) -> None:
    if ident is None:
        reasons[USER_UNRESOLVED] += 1
    else:
        members.users.add(ident)


def add_people(members: Members, people: People, reasons: Counter[str]) -> None:
    """Add the accounts and groups of a role's actors or a custom field to ``members``."""
    for ident in people.users:
        _user(members, ident, reasons)
    members.groups |= people.groups
    reasons[HOLDER_UNRECOGNISED] += people.unrecognised


def _person(members: Members, slot: Slot, reasons: Counter[str], missing: str) -> None:
    state, ident = slot
    if state == "unknown":
        reasons[missing] += 1
    elif state == "user":
        _user(members, ident, reasons)
    # "nobody": explicitly empty, contributes nobody and is exact


def _issue_context(
    members: Members, holder: CheckedHolder, given: Checked, reasons: Counter[str]
) -> None:
    if given.kind == "project":
        reasons[ISSUE_CONTEXT_ABSENT] += 1
    elif holder.type == "reporter":
        _person(members, given.reporter, reasons, ISSUE_CONTEXT_UNKNOWN)
    elif holder.type == "assignee":
        _person(members, given.assignee, reasons, ISSUE_CONTEXT_UNKNOWN)
    elif not holder.value:
        reasons[HOLDER_UNRECOGNISED] += 1
    elif holder.value not in given.fields:
        reasons[ISSUE_CONTEXT_UNKNOWN] += 1
    else:
        found = given.fields[holder.value]
        if holder.type == "userCustomField":
            add_people(members, People(found.users, frozenset()), reasons)
        else:
            members.groups |= found.groups
            reasons[HOLDER_UNRECOGNISED] += found.unrecognised


def _resolve(
    members: Members, holder: CheckedHolder, given: Checked, reasons: Counter[str]
) -> None:
    kind, value = holder.type, holder.value
    if holder.unusable:
        reasons[HOLDER_UNRECOGNISED] += 1
    elif kind == "anyone":
        members.anyone = True
    elif kind == "applicationRole" and value is None:
        members.authenticated = True
    elif kind == "applicationRole" and value is not None and usable(value):
        members.apps.add(value)
    elif kind == "group" and value is not None and usable(value):
        members.groups.add(value)
    elif kind == "user":
        _person(members, holder.user, reasons, USER_UNRESOLVED)
    elif kind == "projectRole" and value:
        if value in given.roles:
            add_people(members, given.roles[value], reasons)
        else:
            reasons[ROLE_UNKNOWN] += 1
    elif kind == "projectLead":
        _person(members, given.lead, reasons, USER_UNRESOLVED)
    elif kind in ISSUE_CONTEXT:
        _issue_context(members, holder, given, reasons)
    else:
        reasons[HOLDER_UNRECOGNISED] += 1


def level_members(
    holders: Iterable[CheckedHolder], given: Checked, reasons: Counter[str]
) -> Members:
    """The members of the level that ``holders`` grant, for the item described by ``given``."""
    members = Members()
    for holder in holders:
        _resolve(members, holder, given, reasons)
    return members
