"""Read access of collaborators and repository teams (``docs/work/M05-1.md`` decisions 4 to 6).

One entry's answer: when it has a ``permissions`` object, its ``pull`` (exactly ``bool``) decides;
a built-in role beside it must agree, a custom role name is decided by ``pull``. Without
``permissions`` the role (``role_name`` for a collaborator, ``permission`` for a team) must be one
of the built-in roles, which all include read; any other word, in any case, is unknown. Roles are
compared exactly: nothing is lower-cased.

A collaborator of type ``User`` with read is a reader; a ``Bot`` is read and validated but grants
nothing; any other account type is unknown. One id listed twice must give the same answer both
times (the same answer twice counts once).
"""

from __future__ import annotations

from brain.connectors.github import unknown_policy as fail
from brain.connectors.github.records_policy import as_object, entries_of, required_id

BUILTIN_ROLES = frozenset({"read", "triage", "write", "maintain", "admin", "pull", "push"})
USER_ACCOUNT = "User"
BOT_ACCOUNT = "Bot"


def reads(entry: dict[str, object], role_key: str, message: str) -> bool:
    """Whether one collaborator or team entry has read access (module docstring)."""
    has_permissions = "permissions" in entry
    has_role = role_key in entry
    if not has_permissions and not has_role:
        raise fail.unknown(message)
    role = entry[role_key] if has_role else None
    if has_role and type(role) is not str:
        raise fail.unknown(message)
    builtin = role in BUILTIN_ROLES
    if not has_permissions:
        if not builtin:
            raise fail.unknown(fail.ACCESS)
        return True
    permissions = as_object(entry["permissions"], message)
    if "pull" not in permissions:
        raise fail.unknown(message)
    pull = permissions["pull"]
    if type(pull) is not bool:
        raise fail.unknown(message)
    if builtin and not pull:
        raise fail.unknown(fail.ACCESS)  # every built-in role includes read
    return pull


def _record(answers: dict[int, object], key: int, answer: object, message: str) -> None:
    if key in answers and answers[key] != answer:
        raise fail.unknown(message)
    answers[key] = answer


def collaborator_readers(listing: object) -> frozenset[int]:
    """The ids of the ``User`` collaborators with read access."""
    answers: dict[int, object] = {}
    for value in entries_of(listing):
        entry = as_object(value, fail.COLLABORATOR)
        user_id = required_id(entry, "id", fail.COLLABORATOR)
        if "type" not in entry or type(entry["type"]) is not str:
            raise fail.unknown(fail.COLLABORATOR)
        account = entry["type"]
        if account != USER_ACCOUNT and account != BOT_ACCOUNT:
            raise fail.unknown(fail.ACCOUNT_TYPE)
        granted = reads(entry, "role_name", fail.COLLABORATOR)
        _record(answers, user_id, (account == USER_ACCOUNT, granted), fail.COLLABORATOR)
    return frozenset(key for key, answer in answers.items() if answer == (True, True))


def team_answers(listing: object) -> dict[int, bool]:
    """Every repository team's id and whether it has read access."""
    answers: dict[int, object] = {}
    for value in entries_of(listing):
        entry = as_object(value, fail.TEAM)
        team_id = required_id(entry, "id", fail.TEAM)
        _record(answers, team_id, reads(entry, "permission", fail.TEAM), fail.TEAM)
    return {key: answer is True for key, answer in answers.items()}
