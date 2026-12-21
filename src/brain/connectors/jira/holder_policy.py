"""Resolution of Jira permission holders to the members of one level (M06-5 decision 3). Pure.

A level's members are markers (``anyone``: everyone, anonymous visitors included;
``authenticated``: every user with access to Jira), application keys, folded group names and user
keys. Each holder resolves as the table of decision 3 says:

- ``anyone``; ``applicationRole`` without a parameter (authenticated) or with one (that app);
- ``group`` with a name; ``user`` by its key (a username is never read as a key, decision 8);
- ``projectRole`` with a role id: the actors of that role in this project, expanded;
- ``reporter``, ``assignee``, ``userCustomField``, ``groupCustomField``: issue context, which a
  ``project`` item does not have (``issue_context_absent``); not given is ``issue_context_unknown``,
  explicitly empty contributes nobody and is exact;
- ``projectLead``: the project's lead;
- anything else, and a holder without the parameter its type needs: nobody
  (``holder_unrecognised``).

A holder that cannot be resolved contributes nobody and adds a reason; the level stays (decision 2).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from brain.connectors.jira.access_check import Checked
from brain.connectors.jira.access_walk import CheckedHolder, People, Slot

# The closed set of reasons a result is inexact (criterion 14).
USER_STATE_UNKNOWN = "user_state_unknown"
USER_UNRESOLVED = "user_unresolved"
MEMBERSHIP_UNKNOWN = "membership_unknown"
LISTING_INCOMPLETE = "listing_incomplete"
ROLE_UNKNOWN = "role_unknown"
ROLE_UNRESOLVED = "role_unresolved"
ISSUE_CONTEXT_ABSENT = "issue_context_absent"
ISSUE_CONTEXT_UNKNOWN = "issue_context_unknown"
HOLDER_UNRECOGNISED = "holder_unrecognised"
ID_UNREPRESENTABLE = "id_unrepresentable"
ANONYMOUS_UNKNOWN = "anonymous_unknown"
REASONS = frozenset(
    {
        USER_STATE_UNKNOWN,
        USER_UNRESOLVED,
        MEMBERSHIP_UNKNOWN,
        LISTING_INCOMPLETE,
        ROLE_UNKNOWN,
        ROLE_UNRESOLVED,
        ISSUE_CONTEXT_ABSENT,
        ISSUE_CONTEXT_UNKNOWN,
        HOLDER_UNRECOGNISED,
        ID_UNREPRESENTABLE,
        ANONYMOUS_UNKNOWN,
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

    def __repr__(self) -> str:
        return f"<Members {len(self.groups)} groups {len(self.users)} users>"


def _user(members: Members, key: str | None, reasons: Counter[str]) -> None:
    if key is None:
        reasons[USER_UNRESOLVED] += 1
    else:
        members.users.add(key)


def add_people(members: Members, people: People, reasons: Counter[str]) -> None:
    """Add the users and groups of a role's actors or a custom field to ``members``."""
    for key in people.users:
        _user(members, key, reasons)
    members.groups |= people.groups
    reasons[HOLDER_UNRECOGNISED] += people.unrecognised


def _person(members: Members, slot: Slot, reasons: Counter[str], missing: str) -> None:
    state, key = slot
    if state == "unknown":
        reasons[missing] += 1
    elif state == "user":
        _user(members, key, reasons)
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
    elif not holder.parameter:
        reasons[HOLDER_UNRECOGNISED] += 1
    elif holder.parameter not in given.fields:
        reasons[ISSUE_CONTEXT_UNKNOWN] += 1
    else:
        value = given.fields[holder.parameter]
        if holder.type == "userCustomField":
            add_people(members, People(value.users, frozenset()), reasons)
        else:
            members.groups |= value.groups


def _resolve(
    members: Members, holder: CheckedHolder, given: Checked, reasons: Counter[str]
) -> None:
    kind, parameter = holder.type, holder.parameter
    if kind == "anyone":
        members.anyone = True
    elif kind == "applicationRole" and parameter is None:
        members.authenticated = True
    elif kind == "applicationRole" and parameter:
        members.apps.add(parameter)
    elif kind == "group" and parameter:
        members.groups.add(parameter)
    elif kind == "user":
        _person(members, holder.user, reasons, USER_UNRESOLVED)
    elif kind == "projectRole" and parameter:
        if parameter in given.roles:
            add_people(members, given.roles[parameter], reasons)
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
