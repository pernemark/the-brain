"""Which rights in the database are expected (``docs/work/M12-36.md`` decision 5). Pure rules on
what ``database_role_reads`` has read; the six roles' rights are in ``database_grants_policy``.

PostgreSQL gives rights in four ways: a membership, an attribute, ownership and an access list. The
**subjects** are the six roles and their users, which are the roles that are a member of one of the
six, directly or not, and may inherit it or ``SET ROLE`` to it. Each function here says what is
expected of a subject, or of ``PUBLIC``; **everything else is a finding**, so no case is named that
would have to be thought of first.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from brain.operations.database_grants_policy import NAMES, Role
from brain.operations.database_rights_policy import Right, rights

ATTRIBUTES: Final = ("SUPERUSER", "CREATEROLE", "CREATEDB", "BYPASSRLS", "REPLICATION")
LOGIN: Final = "LOGIN"
INFORMATION_SCHEMA: Final = "information_schema"
# Its tables and views that a new server opens to nobody.
NOT_OPEN: Final = frozenset(
    {
        "sql_parts",
        "transforms",
        "_pg_foreign_data_wrappers",
        "_pg_foreign_servers",
        "_pg_foreign_table_columns",
        "_pg_foreign_tables",
        "_pg_user_mappings",
    }
)


@dataclass(frozen=True)
class Subject:
    """A role of the server: one of the six (``role``) or one of their users."""

    name: str
    role: Role | None
    attributes: frozenset[str]


@dataclass(frozen=True)
class Membership:
    """``member`` is a member of ``group``."""

    member: str
    group: str
    admin: bool


@dataclass(frozen=True)
class Entry:
    """One right that an access list in force gives. ``grantee`` is None for ``PUBLIC``."""

    catalog: str
    address: tuple[int, int, int]  # as pg_identify_object takes it
    schema: str | None
    name: str
    column: str | None
    kind: str  # the letter acldefault knows the kind of object by
    grantee: str | None
    privilege: str
    grant_option: bool
    server_made: bool  # the object came with the server
    as_installed: bool  # PUBLIC had this right when the server was installed, or by default


def _right(entry: Entry) -> Right | None:
    """The right as the policy writes it, for an object of the platform's schema."""
    if entry.catalog == "pg_namespace":
        return Right("schema", "", None, entry.privilege)
    if entry.catalog == "pg_proc":
        return Right("function", entry.name, None, entry.privilege)
    if entry.catalog in ("pg_class", "pg_attribute"):
        kind = "sequence" if entry.kind == "s" else "table"
        return Right(kind, entry.name, entry.column, entry.privilege)
    return None


def is_expected(
    entry: Entry, *, schema: str, database: str, subjects: Mapping[str, Subject]
) -> bool:
    """Whether the right is one of decision 5's table."""
    everybody = entry.grantee is None
    if entry.catalog == "pg_type":
        return everybody and entry.privilege == "USAGE"
    if entry.catalog == "pg_database":
        return (
            entry.privilege in ("CONNECT", "TEMPORARY")
            and not entry.grant_option
            and (everybody or entry.name == database)
        )
    if entry.catalog == "pg_default_acl":
        return everybody and entry.as_installed
    if entry.schema == schema:
        role = None if entry.grantee is None else subjects[entry.grantee].role
        return role is not None and not entry.grant_option and _right(entry) in rights(role)
    if not everybody or not entry.server_made:
        return False
    if entry.catalog == "pg_namespace" and entry.privilege == "CREATE":
        return False
    return entry.as_installed or _in_information_schema(entry)


def _in_information_schema(entry: Entry) -> bool:
    if entry.schema != INFORMATION_SCHEMA:
        return False
    if entry.catalog == "pg_namespace":
        return entry.privilege == "USAGE"
    return (
        entry.catalog == "pg_class" and entry.privilege == "SELECT" and entry.name not in NOT_OPEN
    )


def missing(entries: Iterable[Entry], *, schema: str, subjects: Mapping[str, Subject]) -> list[str]:
    """A finding for each right of the policy that its role has not got."""
    held: dict[str, set[Right | None]] = {}
    for entry in entries:
        if entry.schema == schema and entry.grantee is not None:
            held.setdefault(entry.grantee, set()).add(_right(entry))
    return [
        f"{name} lacks {right}"
        for name, subject in sorted(subjects.items())
        if subject.role is not None
        for right in sorted(rights(subject.role) - held.get(name, set()), key=str)
    ]


def of_objects(found: Mapping[str, Iterable[str]]) -> list[str]:
    """The objects of the platform's schema, by kind, against the names of the policy."""
    findings = []
    for kind, names in NAMES.items():
        there = set(found.get(kind, ()))
        findings += [f"the policy does not name {kind} {name}" for name in sorted(there - names)]
        findings += [f"the schema has no {kind} {name}" for name in sorted(names - there)]
    return findings


def of_memberships(memberships: Iterable[Membership], subjects: Mapping[str, Subject]) -> list[str]:
    """Expected: a user is a member of one of the six, without the admin option."""
    listed = list(memberships)
    six = {name for name, subject in subjects.items() if subject.role is not None}
    groups: dict[str, set[str]] = {}
    for each in listed:
        groups.setdefault(each.member, set()).add(each.group)
    return [
        f"{each.member} is a member of {each.group}" + (" with admin option" if each.admin else "")
        for each in listed
        if each.admin
        or each.member in six
        or each.group not in six
        or len(groups[each.member] & six) != 1
    ]


def of_attributes(subjects: Iterable[Subject]) -> list[str]:
    """Expected: none, but ``LOGIN`` for a user."""
    return [
        f"{subject.name} has the attribute {attribute}"
        for subject in subjects
        for attribute in sorted(subject.attributes)
        if attribute != LOGIN or subject.role is not None
    ]
