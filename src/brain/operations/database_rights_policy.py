"""One right of a database role, and every right that the policy gives a role
(``brain.operations.database_grants_policy``; ``docs/work/M12-36.md`` decisions 1 to 3). Pure."""

from __future__ import annotations

from dataclasses import dataclass

from brain.operations.database_grants_policy import (
    EVERY,
    FUNCTIONS,
    SEQUENCES,
    TABLES,
    Role,
)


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
