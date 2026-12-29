"""What ``service_identity_commands`` reads before it writes, and what the page and the routes are
shown of it (``docs/work/M12-85.md``): whose name is an operator's, the sources by their names, and
what a set would give and take away.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import psycopg

from brain.core import service_identities
from brain.core.principals import is_name
from brain.core.service_identities import HeldIdentity, InvalidServiceIdentity
from brain.core.service_identity_held import held
from brain.operations.operator_access import MCP_NAME
from brain.operations.request_shown_policy import CONSOLE_NAME

Conn = psycopg.AsyncConnection[Any]
Fields = dict[str, object]

SOURCES: Final = "sources"
PRINCIPALS: Final = "principals"
ON: Final = "on"
OFF: Final = "off"
GONE: Final = "removed"

UNKNOWN: Final = "unknown"
OPERATOR: Final = "operator"
EXISTS: Final = "exists"
CHANGED: Final = "changed"
REMOVED: Final = "removed"
NO_SOURCE: Final = "no_source"
INVALID: Final = "invalid"

_SOURCES: Final = "SELECT id, name, enabled, removed_at IS NOT NULL FROM sources"


class Refused(Exception):
    """Nothing was written. ``code`` is one of the fixed codes above; no value is held."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, repr=False)
class Difference:
    """What a set would give and take away, as principals or as ids of sources."""

    added: frozenset[Any]
    removed: frozenset[Any]


def reserved(name: str, listed: Collection[str]) -> bool:
    """Whether this name is an operator's: never given anything to read."""
    return name in (CONSOLE_NAME, MCP_NAME) or name in listed


async def known_sources(conn: Conn) -> dict[UUID, tuple[str, str]]:
    """Each source by id: its name and whether it is on, off or removed."""
    cursor = await conn.execute(_SOURCES)
    return {
        row[0]: (str(row[1]), GONE if row[3] else ON if row[2] else OFF)
        for row in await cursor.fetchall()
    }


def shown_sources(known: dict[UUID, tuple[str, str]], ids: Collection[UUID]) -> list[Fields]:
    """These sources as an operator sees them, by name."""
    found = sorted(known.get(each, (str(each), GONE)) for each in ids)
    return [{"name": name, "state": state} for name, state in found]


def source_names(known: dict[UUID, tuple[str, str]], ids: Collection[UUID]) -> list[str]:
    return sorted(known.get(each, (str(each), GONE))[0] for each in ids)


async def wanted(conn: Conn, kind: str, values: Sequence[str]) -> frozenset[Any]:
    """What a set of ``kind`` names, as it is stored. An unknown or removed source and a
    principal that no identity may hold are refused, before anything is written."""
    if kind == PRINCIPALS:
        try:
            return frozenset(service_identities.validated_principals(list(values)))
        except InvalidServiceIdentity:
            raise Refused(INVALID) from None
    by_name = {
        name: (source_id, state) for source_id, (name, state) in (await known_sources(conn)).items()
    }
    found: set[UUID] = set()
    for name in values:
        if name not in by_name:
            raise Refused(NO_SOURCE)
        source_id, state = by_name[name]
        if state == GONE:
            raise Refused(REMOVED)
        found.add(source_id)
    return frozenset(found)


def difference(identity: HeldIdentity, kind: str, values: frozenset[Any]) -> Difference:
    held: frozenset[Any] = identity.sources if kind == SOURCES else identity.principals
    return Difference(values - held, held - values)


async def read(conn: Conn, name: str, *, lock: bool = False) -> HeldIdentity:
    found = await held(conn, name, lock=lock) if is_name(name) else None
    if found is None:
        raise Refused(UNKNOWN)
    return found
