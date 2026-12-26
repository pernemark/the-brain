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

**What is done in that name ends with it** (``docs/work/M13-38.md`` decisions 3 and 4): ``disable``
ends the requests that are queued or under way in the name, and ``enable`` those that are left, so
that nothing from before goes on once the name acts again. Lock order: the requests, then the
identity.

The connection must be in autocommit mode. Audit records hold no name.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg

from brain.core import operator_request_stop as request_stop
from brain.core import service_identities
from brain.core.operator_request_stop import COMMAND, MOST_SECONDS, Ended
from brain.core.principals import is_name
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

_BOUND: Final = f"SET LOCAL statement_timeout = {int(MOST_SECONDS * 1000)}"


class Refused(Exception):
    """No identity was written. ``code`` is one of the fixed codes above."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class NotEnded(Exception):
    """The requests of the name were not ended, for the error of this class. ``written`` is what
    :func:`disable` has done, which is committed; None: there is no such identity."""

    def __init__(self, written: Fields | None, error: str) -> None:
        super().__init__("requests not ended")
        self.written = written
        self.error = error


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
    """Switch it on. Whether it was off is read under its lock alone: a look before that could say
    "on" beside a ``disable`` that runs. One that is on keeps its requests. When they cannot be
    ended in time the identity stays off."""
    if name not in listed:
        raise Refused(NOT_LISTED)
    requests = request_stop.in_name(name)
    count = 0
    async with _write(conn):
        held = await request_stop.hold(conn, requests, left=COMMAND)
        found = await _locked(conn, name)
        if not found.empty:
            raise Refused(NOT_EMPTY)
        if not found.enabled:
            count = await request_stop.end(conn, held)
        changed = await service_identities.set_enabled(conn, name, True)
    Ended(requests, count).record()
    return _written("enabled", True, changed)


async def disable(conn: Conn, name: str) -> Fields:
    """The emergency stop, for any name and whatever the identity holds. An unknown name is refused:
    a mistyped one must never look like nothing to do.

    Off is committed before the requests are looked at. The second transaction switches it off once
    more, also when they could not be ended: a step of a request that was past its ``extend`` can
    have switched it on between the two. Each statement there has the limit of that ending, so it
    waits for nobody for ever."""
    if not is_name(name):
        raise Refused(UNKNOWN)
    async with _write(conn):
        there = await service_identities.state(conn, name, lock=True) is not None
        changed = there and await service_identities.set_enabled(conn, name, False)
    written = _written("disabled", False, changed) if there else None
    requests = request_stop.in_name(name)
    try:
        async with _write(conn):
            await conn.execute(_BOUND)
            ended = await request_stop.end_or_go_on(conn, requests, left=COMMAND)
            again = await service_identities.set_enabled(conn, name, False)
    except Exception as error:
        ended, again = Ended(requests, error=type(error).__name__), False
    ended.record()
    if again:
        written = _written("disabled", False, True)
    if ended.error is not None:
        raise NotEnded(written, ended.error)
    if written is None:
        raise Refused(UNKNOWN)
    return written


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
