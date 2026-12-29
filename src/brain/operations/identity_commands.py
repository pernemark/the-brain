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
ends the requests that are queued or under way in the name, and those that would add or enable it
(``docs/work/M13-25.md`` decision 7), and ``enable`` those that are left, so that nothing from
before goes on once the name acts again. Lock order: the requests, then the identity.

**"Disabled" is said only when it holds.** ``disable`` that could not end the requests, or could not
have the identity's row in time, says :class:`NotEnded`: a request that goes on can switch the name
on again.

``add``, ``enable`` and ``disable`` are also steps of requests (``command_step``): each then runs
in a savepoint of the step's transaction.

The connection must be in autocommit mode. Audit records hold no name.
"""

from __future__ import annotations

import asyncio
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
from brain.operations.command_step import Record, Step, end_requests, keep, limit_to_rest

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
    """No identity was written. ``code`` is one of the fixed codes above. ``stopped_add``: a
    request that would have added the name was ended all the same."""

    def __init__(self, code: str, *, stopped_add: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.stopped_add = stopped_add


class NotEnded(Exception):
    """The identity is not known to be off, for the error of this class. ``unknown``: there is none
    of this name, now."""

    def __init__(self, error: str, *, unknown: bool = False) -> None:
        super().__init__("requests not ended")
        self.error = error
        self.unknown = unknown


@asynccontextmanager
async def _write(conn: Conn, step: Step | None = None) -> AsyncIterator[None]:
    """A transaction in which each statement sees what others committed before it. In a step, a
    savepoint of its transaction, which is one already."""
    async with conn.transaction():
        if step is None:
            await conn.execute(_NEWEST)
        yield


async def _locked(conn: Conn, name: str) -> IdentityState:
    found = await service_identities.state(conn, name, lock=True)
    if found is None:
        raise Refused(UNKNOWN)
    return found


def _written(action: str, enabled: bool, changed: bool, step: Step | None) -> Fields:
    if changed:
        keep(Record(logger, f"operator identity {action}"), step)
    return {"state": "enabled" if enabled else "disabled", "changed": changed}


def _record(ended: Ended, step: Step | None) -> None:
    if step is None:
        ended.record()
    else:
        step.ended.append(ended)


async def add(conn: Conn, name: str, listed: Collection[str], step: Step | None = None) -> Fields:
    """Store an enabled, empty identity. An existing one is left as it is: enabled and empty is
    success; disabled is refused, since somebody locked it out."""
    if name not in listed:
        raise Refused(NOT_LISTED)
    async with _write(conn, step):
        if step is not None:
            await step.extend()
        stored = await service_identities.add(conn, name, description=DESCRIPTION)
        found = await _locked(conn, name)
        if not found.enabled:
            raise Refused(DISABLED)
        if not found.empty:
            raise Refused(NOT_EMPTY)
    return _written("added", True, stored, step)


async def enable(
    conn: Conn, name: str, listed: Collection[str], step: Step | None = None
) -> Fields:
    """Switch it on. Whether it was off is read under its lock alone: a look before that could say
    "on" beside a ``disable`` that runs. One that is on keeps its requests. When they cannot be
    ended in time the identity stays off."""
    if name not in listed:
        raise Refused(NOT_LISTED)
    requests = request_stop.in_name(name)
    count = 0
    async with _write(conn, step):
        own = None if step is None else step.number
        held = await request_stop.hold(conn, requests, left=COMMAND, own=own)
        if step is not None:
            await step.extend()
        found = await _locked(conn, name)
        if not found.empty:
            raise Refused(NOT_EMPTY)
        if not found.enabled:
            count = await request_stop.end(conn, held)
        changed = await service_identities.set_enabled(conn, name, True)
    _record(Ended(requests, count), step)
    return _written("enabled", True, changed, step)


async def _off(conn: Conn, name: str) -> tuple[bool, bool]:
    """Whether there is such an identity, and whether it was on: its row locked first, so that a
    switching on that is written and not committed is waited for, and then undone."""
    there = await service_identities.state(conn, name, lock=True) is not None
    return there, there and await service_identities.set_enabled(conn, name, False)


async def _end_and_off(conn: Conn, name: str, step: Step | None) -> tuple[Ended, bool, bool]:
    """In one transaction: end the requests, then switch the identity off."""
    requests = request_stop.stopping(name)
    async with _write(conn, step):
        if step is None:
            await conn.execute(_BOUND)
        began = asyncio.get_running_loop().time()
        ended = await end_requests(conn, requests, step)
        await limit_to_rest(conn, began, asyncio.get_running_loop().time())
        there, changed = await _off(conn, name)
    return ended, there, changed


def _not_known(error: str, there: bool, step: Step | None) -> NotEnded:
    keep(Record(logger, "operator identity not known to be off", level=logging.WARNING), step)
    return NotEnded(error, unknown=not there)


async def disable(conn: Conn, name: str, step: Step | None = None) -> Fields:
    """The emergency stop, for any name and whatever the identity holds. An unknown name is refused:
    a mistyped one must never look like nothing to do. The requests are ended all the same.

    The command commits "off" before it looks at the requests, and switches off once more after
    them: a step of a request that was past its ``extend`` can have switched it on between the two.
    Each statement has a limit, so it waits for nobody for ever. A step of a request does all in
    its one transaction."""
    if not is_name(name):
        raise Refused(UNKNOWN)
    first_error, first_changed = None, False
    if step is None:
        try:
            async with _write(conn):
                await conn.execute(_BOUND)
                first_changed = (await _off(conn, name))[1]
        except Exception as error:
            first_error = type(error).__name__
    try:
        ended, there, changed = await _end_and_off(conn, name, step)
    except Exception as error:
        if step is not None and not isinstance(error, psycopg.errors.QueryCanceled):
            raise
        ended = Ended(request_stop.stopping(name), error=type(error).__name__)
        there, changed = True, False
    _record(ended, step)
    unknown = ended.error or first_error
    if unknown is not None:
        raise _not_known(unknown, there, step)
    if not there:
        raise Refused(UNKNOWN, stopped_add=ended.added)
    return _written("disabled", False, first_changed or changed, step)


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
