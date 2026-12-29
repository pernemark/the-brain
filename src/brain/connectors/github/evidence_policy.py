"""Repository records to ``PermissionEvidence`` (``docs/work/M05-1.md``, spec D1, D5, D13).

:func:`repository_evidence` is the one rule every GitHub item uses for a repository and everything
in it. It is pure and keeps no state: revocation is observed when the records are read again.

Visibility: ``public`` is exactly ``{public}`` on a host that serves public repositories to anyone
(``anonymous_public=True``) and exactly ``{github:instance-users/<host>}`` otherwise; neither reads
the listings. ``private`` is the grants below; ``internal`` is the grants plus the owning
organisation's members (narrower than GitHub, never wider). A disabled repository is readable by
nobody: the empty set. Archived and forked repositories are mapped like any other, from their own
records only.

Grants: every ``User`` collaborator with read, every repository team with read and each of its
descendants in the organisation's team tree, and the owner of a repository owned by a user
account. The organisation's base permission is not read: the collaborator listing with
``affiliation=all`` already holds the members it admits.

A team inherits only what two readings of the tree and of the repository's teams agree on
(``team_tree_policy``, ``docs/work/M05-24.md`` decision 7). So whoever is named could read at one
moment of the reading, and the evidence says ``at_one_moment``, except where teams below a team
were counted from one reading only.

All or nothing: the mapping returns complete evidence or raises :class:`PermissionUnknown` with a
fixed message; there is no partial evidence and no error path that produces ``public``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.access_policy import collaborator_readers, team_answers
from brain.connectors.github.principal_ids_policy import (
    checked_host,
    checked_id,
    instance_users_principal,
    org_members_principal,
    team_principal,
    user_principal,
)
from brain.connectors.github.records_policy import (
    Listing,
    RepositoryRecord,
    TeamTree,
    entries_of,
    read_repository,
)
from brain.connectors.github.team_tree_policy import (
    in_both,
    inherits,
    read_tree,
    with_descendants,
)
from brain.core.connector_api import (
    PUBLIC,
    InvalidPrincipal,
    InvalidValue,
    PermissionEvidence,
)

MAX_PRINCIPALS = 50_000


@dataclass(frozen=True, repr=False)
class Again:
    """The second reading: the organisation's tree, and then the repository's teams."""

    team_tree: TeamTree
    teams: Listing

    def __repr__(self) -> str:
        return "<Again>"


def repository_evidence(
    *,
    host: str,
    anonymous_public: bool,
    repository_id: int,
    repository: object,
    collaborators: Listing | None,
    teams: Listing | None,
    team_tree: TeamTree | None,
    read_at: datetime,
    again: Again | None = None,
) -> PermissionEvidence:
    """The evidence of one repository, as read at ``read_at`` (module docstring).

    ``repository`` is the decoded body of ``GET /repositories/{repository_id}``; ``collaborators``
    a :class:`Listing` of ``GET /repositories/{repository_id}/collaborators?affiliation=all``;
    ``teams`` a :class:`Listing` of ``GET /repositories/{repository_id}/teams``; ``team_tree`` a
    :class:`TeamTree` of the owning organisation's ``GET /orgs/{org}/teams`` (or the same listing by
    organisation id). Each may be ``None`` where the repository does not need it. ``again`` is the
    second reading, needed where ``team_tree_policy.inherits``. ``read_at`` is the platform's clock,
    taken before the first request for these records.
    """
    checked_host(host)
    if type(anonymous_public) is not bool:
        raise fail.unknown(fail.FLAG)
    record = read_repository(repository, checked_id(repository_id))
    at_one_moment = True
    if record.disabled:
        principals: set[str] = set()
    elif record.visibility == "public":
        principals = {PUBLIC} if anonymous_public else {instance_users_principal(host)}
    else:
        principals = _grants(host, record, collaborators, teams, team_tree, again)
        if again is None and type(teams) is Listing and type(team_tree) is TeamTree:
            at_one_moment = not inherits(teams, team_tree, record.owner_id)
        if record.visibility == "internal":
            principals.add(org_members_principal(host, record.owner_id))
    if len(principals) > MAX_PRINCIPALS:
        raise fail.unknown(fail.TOO_MANY)
    return _evidence(principals, read_at, at_one_moment)


def _grants(
    host: str,
    record: RepositoryRecord,
    collaborators: object,
    teams: object,
    team_tree: object,
    again: Again | None,
) -> set[str]:
    if collaborators is None:
        raise fail.unknown(fail.LISTING)
    granted = {user_principal(host, user_id) for user_id in collaborator_readers(collaborators)}
    if record.owner_is_user:
        if team_tree is not None or (teams is not None and entries_of(teams)):
            raise fail.unknown(fail.USER_TEAMS)
        granted.add(user_principal(host, record.owner_id))
        return granted
    if teams is None:
        raise fail.unknown(fail.LISTING)
    answers = team_answers(teams)
    reading = [team_id for team_id, read in answers.items() if read]
    if team_tree is None:
        if reading:
            raise fail.unknown(fail.TREE)
        return granted
    children = read_tree(team_tree, record.owner_id)
    if any(team_id not in children for team_id in answers):
        raise fail.unknown(fail.TREE)  # a repository team missing from the organisation's tree
    if again is not None:
        twice = team_answers(again.teams)
        reading = [team_id for team_id in reading if twice.get(team_id)]
        children = in_both(children, read_tree(again.team_tree, record.owner_id))
    granted.update(team_principal(host, team_id) for team_id in with_descendants(reading, children))
    return granted


def _evidence(principals: set[str], read_at: datetime, at_one_moment: bool) -> PermissionEvidence:
    # PermissionEvidence refuses an invalid read_at with its own error; the mapping raises its own
    # fixed message after the `except` block has ended, so nothing is chained to it.
    evidence: PermissionEvidence | None
    try:
        evidence = PermissionEvidence(principals, read_at, at_one_moment=at_one_moment)
    except (InvalidValue, InvalidPrincipal):
        evidence = None
    if evidence is None:
        raise fail.unknown(fail.READ_AT)
    return evidence
