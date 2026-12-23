"""The four subcommands of ``python -m brain.operations.operator_identity``, over a connection
(``docs/work/M13-7.md`` decision 10).

**An operator identity is empty**: no principals and no sources, so the operator's credential reads
nothing through the read API. ``add`` and ``enable`` therefore take only a name that
``BRAIN_OPERATOR_IDENTITIES`` lists, and refuse an identity that holds anything. ``disable`` and
``show`` take any name: switching off is the emergency stop. The command never removes a principal
or a source.

The rows are read and written only through ``brain.core.service_identities``. Each write is one READ
COMMITTED transaction that holds the identity's row lock, which every writer of its principals and
sources takes too: ``enable`` succeeds only on an identity that is empty when it commits. What is
given to it later is not this command's matter; ``show`` tells.

The connection must be in autocommit mode. Audit records hold no name.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg

from brain.core import service_identities
from brain.core.service_identities import IdentityState

Conn = psycopg.AsyncConnection[Any]
Fields = dict[str, object]

logger = logging.getLogger("brain.operations.operator_identity")

NOT_LISTED: Final = "not_listed"
UNKNOWN: Final = "unknown"
DISABLED: Final = "disabled"
NOT_EMPTY: Final = "not_empty"
DESCRIPTION: Final = "operator"
_NEWEST: Final = b"SET TRANSACTION ISOLATION LEVEL READ COMMITTED"


class Refused(Exception):
    """Nothing was written. ``code`` is one of the fixed codes above."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@asynccontextmanager
async def _write(conn: Conn) -> AsyncIterator[None]:
    """A transaction in which each statement sees what others committed before it."""
    async with conn.transaction():
        await conn.execute(_NEWEST)
        yield


async def _locked(conn: Conn, name: str) -> IdentityState:
    found = await service_identities.state(conn, name, lock=True)
    if found is None:
        raise Refused(UNKNOWN)
    return found


def _written(action: str, enabled: bool, changed: bool) -> Fields:
    if changed:
        logger.info(f"operator identity {action}")
    return {"state": "enabled" if enabled else "disabled", "changed": changed}


async def add(conn: Conn, name: str, listed: Collection[str]) -> Fields:
    """Store an enabled, empty identity. An existing one is left as it is: enabled and empty is
    success; disabled is refused, since somebody locked it out."""
    if name not in listed:
        raise Refused(NOT_LISTED)
    async with _write(conn):
        stored = await service_identities.add(conn, name, description=DESCRIPTION)
        found = await _locked(conn, name)
        if not found.enabled:
            raise Refused(DISABLED)
        if not found.empty:
            raise Refused(NOT_EMPTY)
    return _written("added", True, stored)


async def enable(conn: Conn, name: str, listed: Collection[str]) -> Fields:
    if name not in listed:
        raise Refused(NOT_LISTED)
    async with _write(conn):
        if not (await _locked(conn, name)).empty:
            raise Refused(NOT_EMPTY)
        changed = await service_identities.set_enabled(conn, name, True)
    return _written("enabled", True, changed)


async def disable(conn: Conn, name: str) -> Fields:
    """The emergency stop, for any name and whatever the identity holds. An unknown name is refused:
    a mistyped one must never look like nothing to do."""
    async with _write(conn):
        await _locked(conn, name)
        changed = await service_identities.set_enabled(conn, name, False)
    return _written("disabled", False, changed)


async def show(conn: Conn, name: str, listed: Collection[str]) -> Fields:
    found = await service_identities.state(conn, name)
    if found is None:
        raise Refused(UNKNOWN)
    return {
        "state": "enabled" if found.enabled else "disabled",
        "principals": found.principals,
        "sources": found.sources,
        "listed": name in listed,
    }
