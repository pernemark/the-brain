"""What each database role may do (``docs/work/M12-36.md`` decisions 1 to 3): the one table that the
command ``brain.operations.database_roles`` applies and checks. Pure data.

Every table, view, sequence and function of the platform's schema has a row, also one that no role
needs: a migration that adds an object adds its row, or ``apply`` refuses. Those of the tables and
views are in ``database_grants_tables_policy``, which only this module takes them from. A role
without an entry has no right. ``USAGE`` on the schema goes to all six; nobody has ``CREATE``,
``TRUNCATE``, ``REFERENCES``, ``TRIGGER`` or a grant option.

The rights were found by running the processes (``docs/developer-commands.md``, "Database roles");
``tests/operations/test_role_minimum.py`` shows that none is superfluous. A process that needs more
than decision 3's bounds is a question for the Architect, not a reason to add a right.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from brain.operations.database_grants_tables_policy import (
    CONSOLE,
    DELETE,
    EVERY,
    INSERT,
    OPERATOR,
    PURGE,
    SELECT,
    TABLES,
    UPDATE,
    WORKER,
    Role,
)

__all__ = [
    "DELETE",
    "EVERY",
    "FUNCTIONS",
    "INSERT",
    "NAMES",
    "SELECT",
    "SEQUENCES",
    "TABLES",
    "UPDATE",
    "Right",
    "Role",
    "rights",
]

# ``USAGE`` allows the next number; nobody may set one back.
SEQUENCES: Final[Mapping[str, tuple[Role, ...]]] = {
    "asset_changes_seq_seq": (),  # an identity column needs no right on it
    "operator_requests_number_seq": (),  # the same
    "search_index_writes_seq": (WORKER, OPERATOR, PURGE),
}
# The first two are called by the constraints of a credential's binding, as the role that writes it.
FUNCTIONS: Final[Mapping[str, tuple[Role, ...]]] = {
    "secret_names_are_names(text[])": (CONSOLE, OPERATOR),
    "secret_names_are_distinct(text[])": (CONSOLE, OPERATOR),
    # Those of triggers: nobody calls them.
    "permission_evidence_refuse_update()": (),
    "operator_requests_guard()": (),
    "sources_refuse_unconfirmed()": (),
    "service_identities_new_version()": (),
    "service_identities_touch()": (),
}
NAMES: Final[Mapping[str, frozenset[str]]] = {
    "table": frozenset(TABLES),
    "sequence": frozenset(SEQUENCES),
    "function": frozenset(FUNCTIONS),
}


@dataclass(frozen=True)
class Right:
    """One right on the schema (``kind`` ``schema``, no name) or an object in it."""

    kind: str
    name: str
    column: str | None
    privilege: str

    def __str__(self) -> str:
        column = "" if self.column is None else f" ({self.column})"
        return f"{self.privilege}{column} on {self.kind} {self.name}".rstrip()


def rights(role: Role) -> frozenset[Right]:
    """Every right of ``role``, one for each column that is named."""
    found = {Right("schema", "", None, "USAGE")}
    for table, held in TABLES.items():
        for privilege, columns in held.get(role, {}).items():
            named = [None] if columns == EVERY else columns
            found |= {Right("table", table, column, privilege) for column in named}
    for sequence, roles in SEQUENCES.items():
        if role in roles:
            found.add(Right("sequence", sequence, None, "USAGE"))
    for function, roles in FUNCTIONS.items():
        if role in roles:
            found.add(Right("function", function, None, "EXECUTE"))
    return frozenset(found)
