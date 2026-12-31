"""The reading service identities, over a connection (``docs/work/M12-85.md``): what
``python -m brain.operations.service_identity``, the routes of the operator MCP server
(``identity_routes``) and the steps of confirmed requests (``request_reader_steps``) do.

**Never an operator.** A name that ``BRAIN_OPERATOR_IDENTITIES`` lists, the console's own and the
client's own are refused by all but the reads: an operator identity is empty, and this gives an
identity something to read (:func:`reserved`).

**What a set does is worked out under the row lock,** by comparing it with what is held: what it
takes away and what it gives. An empty set means none, never all.

**What was taken away stays away:** ``disable`` and each set that takes something away, or gives
nothing new, end the queued and taken requests that would give it again
(``operator_request_stop.stopping``). One that gives nothing new has still said what the identity
may have, also when it holds that already (``docs/work/M12-123.md``). Lock order: the requests,
then the identity. Every change that a request makes is bound to the digest of the identity as it
was read, which says nothing of what is held, so it also fails after any change since.

The rows are written through ``brain.core.service_identities`` alone. The connection of a command
is in autocommit mode; a step or a route gives a :class:`~brain.operations.command_step.Step` and
runs in its own transaction, in a savepoint. Records name the identity and numbers, no principal.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from typing import Any, Final

import psycopg
from psycopg.pq import TransactionStatus

from brain.core import operator_request_stop as request_stop
from brain.core import service_identities
from brain.core.operator_request_stop import COMMAND, Ended
from brain.core.principals import is_name
from brain.core.service_identities import HeldIdentity
from brain.operations import identity_commands
from brain.operations.command_step import Record, Step, keep
from brain.operations.service_identity_reads import (
    CHANGED,
    EXISTS,
    INVALID,
    NO_SOURCE,
    OPERATOR,
    PRINCIPALS,
    REMOVED,
    SOURCES,
    UNKNOWN,
    Difference,
    Refused,
    difference,
    known_sources,
    read,
    reserved,
    shown_sources,
    source_names,
    wanted,
)

Conn = psycopg.AsyncConnection[Any]
Fields = dict[str, object]

__all__ = [
    "CHANGED",
    "EXISTS",
    "INVALID",
    "NO_SOURCE",
    "OPERATOR",
    "PRINCIPALS",
    "REMOVED",
    "SOURCES",
    "UNKNOWN",
    "Difference",
    "Fields",
    "NotEnded",
    "Refused",
    "add",
    "change",
    "difference",
    "disable",
    "enable",
    "known_sources",
    "listing",
    "read",
    "reserved",
    "show",
    "shown_sources",
    "source_names",
    "summary",
    "wanted",
]

logger = logging.getLogger("brain.operations.service_identity")

_NEWEST: Final = b"SET TRANSACTION ISOLATION LEVEL READ COMMITTED"


class NotEnded(Exception):
    """The change is written, but the requests that would undo it may go on, for the error of
    this class. ``done``: what was written."""

    def __init__(self, error: str, done: Fields) -> None:
        super().__init__("requests not ended")
        self.error = error
        self.done = done


def _writable(name: str, listed: Collection[str]) -> None:
    if not is_name(name):
        raise Refused(INVALID)
    if reserved(name, listed):
        raise Refused(OPERATOR)


@asynccontextmanager
async def _write(conn: Conn, step: Step | None) -> AsyncIterator[None]:
    """A transaction in which each statement sees what others committed before it; in a step or a
    route a savepoint of its transaction."""
    async with conn.transaction():
        if step is None:
            await conn.execute(_NEWEST)
        yield


def _state(enabled: bool) -> str:
    return "enabled" if enabled else "disabled"


def summary(identity: HeldIdentity) -> Fields:
    """The state and the numbers, and no principal."""
    return {
        "name": identity.name,
        "state": _state(identity.enabled),
        "principals": len(identity.principals),
        "sources": len(identity.sources),
    }


async def listing(conn: Conn, listed: Collection[str]) -> list[Fields]:
    return [
        {**summary(each), "operator": reserved(each.name, listed)}
        for each in await service_identities.every(conn)
    ]


async def show(conn: Conn, name: str, listed: Collection[str]) -> Fields:
    """All that it holds, with the digest that ``enable`` and a client's change send back. The
    one statement of :func:`~brain.core.service_identity_held.held` reads it from one snapshot."""
    found = await read(conn, name)
    return {
        "name": found.name,
        "state": _state(found.enabled),
        "operator": reserved(name, listed),
        "principals": sorted(found.principals),
        "sources": shown_sources(await known_sources(conn), found.sources),
        "digest": found.digest,
    }


def _record(action: str, name: str, step: Step | None, **numbers: int) -> None:
    keep(Record(logger, f"service identity {action}", {"identity": name, **numbers}), step)


async def add(conn: Conn, name: str, listed: Collection[str], step: Step | None = None) -> Fields:
    """Store it switched off and empty. Repeating that is no error; one that is on or holds
    something is refused."""
    _writable(name, listed)
    async with _write(conn, step):
        if step is not None:
            await step.extend()
        stored = await service_identities.add(conn, name, enabled=False)
        found = await read(conn, name, lock=True)
        if found.enabled or found.principals or found.sources:
            raise Refused(EXISTS)
    if stored:
        _record("added", name, step)
    return {"state": "disabled", "changed": stored}


async def enable(
    conn: Conn, name: str, expected: str, listed: Collection[str], step: Step | None = None
) -> Fields:
    """Switch it on, when it holds what ``expected`` is the digest of: what was looked at."""
    _writable(name, listed)
    async with _write(conn, step):
        if step is not None:
            await step.extend()
        found = await read(conn, name, lock=True)
        if found.digest != expected:
            raise Refused(CHANGED)
        changed = await service_identities.set_enabled(conn, name, True)
    if changed:
        counts = {"principals": len(found.principals), "sources": len(found.sources)}
        _record("enabled", name, step, **counts)
    return {"state": "enabled", "changed": changed}


async def disable(
    conn: Conn, name: str, listed: Collection[str], step: Step | None = None
) -> Fields:
    """Switch it off, and end what would switch it on again: ``identity_commands.disable``, whose
    :class:`~brain.operations.identity_commands.NotEnded` says that it is not known to be off."""
    _writable(name, listed)
    try:
        written = await identity_commands.disable(conn, name, step)
    except identity_commands.Refused:
        raise Refused(UNKNOWN) from None
    if written["changed"]:
        _record("disabled", name, step)
    return written


async def _hold(
    conn: Conn, name: str, step: Step | None
) -> tuple[request_stop.Held | None, str | None]:
    """Lock the requests that would give something to ``name``, before its row. In a savepoint:
    an error is given back and not raised, so that what is taken away is written all the same."""
    own = None if step is None else step.number
    try:
        async with conn.transaction():
            which = request_stop.stopping(name)
            return await request_stop.hold(conn, which, left=COMMAND, own=own), None
    except Exception as error:
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise
        return None, type(error).__name__


async def change(
    conn: Conn,
    name: str,
    kind: str,
    values: Sequence[str],
    listed: Collection[str],
    *,
    expected: str | None = None,
    step: Step | None = None,
) -> Fields:
    """Replace the sources or the principals. ``expected``, the digest of what was looked at, is
    that of a request or of a client; a command replaces the set as it is."""
    _writable(name, listed)
    requests = request_stop.stopping(name)
    ended: Ended | None = None
    async with _write(conn, step):
        held, error = await _hold(conn, name, step)
        if step is not None:
            await step.extend()
        found = await read(conn, name, lock=True)
        if expected is not None and found.digest != expected:
            raise Refused(CHANGED)
        new = await wanted(conn, kind, values)
        found_difference = difference(found, kind, new)
        if kind == SOURCES:
            await service_identities.set_sources(conn, name, sorted(new))
            known = await known_sources(conn)
            added = source_names(known, found_difference.added)
            removed = source_names(known, found_difference.removed)
        else:
            await service_identities.set_principals(conn, name, sorted(new))
            added = sorted(found_difference.added)
            removed = sorted(found_difference.removed)
        # Also a set that changes nothing: whoever writes it has said what the identity may have.
        ends = bool(found_difference.removed) or not found_difference.added
        if ends and held is not None:
            try:
                async with conn.transaction():
                    ended = await request_stop.ended(conn, requests, held)
            except Exception as raised:
                if conn.info.transaction_status != TransactionStatus.INTRANS:
                    raise
                error = type(raised).__name__
    if ended is not None:
        if step is None:
            ended.record()
        else:
            step.ended.append(ended)
    changed = bool(added or removed)
    if changed:
        _record(f"{kind} set", name, step, added=len(added), removed=len(removed), held=len(new))
    written: Fields = {
        "state": _state(found.enabled),
        "changed": changed,
        "added": added,
        "removed": removed,
    }
    if ends and error is not None:
        raise NotEnded(error, written)
    return written
