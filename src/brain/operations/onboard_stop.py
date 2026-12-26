"""What takes away again: a source's binding (:func:`unbind`) and its switch (:func:`disable`), over
a connection. Each does its work in one transaction, or in a savepoint of the caller's, under the
row lock, and records it as ``brain.operations.onboard`` does. Neither reads the settings, so both
work for a row that the catalog would refuse, or whose settings cannot be read at all (M13-6
decision 17, M13-7 decision 12).

**Each ends the requests that would undo it** (``docs/work/M13-38.md`` decision 2), also when the
source was off already or had no approval. "Off" is written first and does not hang on that: when
the requests cannot be ended it is committed all the same, and the caller is told
(:attr:`Stopped.requests`). The caller records them once its transaction is committed, and says that
they were not ended: whoever asked does it again.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from brain.core import operator_request_stop as request_stop
from brain.core.catalog import secret_bindings, sources
from brain.core.catalog.sources import SourceState
from brain.core.operator_request_stop import APPROVE, COMMAND, ENABLE, Ended
from brain.operations.onboard import audit
from brain.operations.onboard_source import NOT_FOUND, REMOVED, Conn, Refused

Left = Callable[[], float]
"""The seconds that are left to a request of the console (``operator_read.Budget.left``)."""


@dataclass(frozen=True, repr=False)
class Stopped:
    """``changed``: there was something to take away. ``requests``: how ending them went."""

    changed: bool
    requests: Ended

    def __repr__(self) -> str:
        return "<Stopped>"


async def _locked(conn: Conn, source_id: UUID) -> SourceState:
    row = await sources.lock_state(conn, source_id)
    if row is None:
        raise Refused(NOT_FOUND, "unknown source")
    if row.removed_at is not None:
        raise Refused(REMOVED, "the source was removed", source_id=row.id)
    return row


def _of_a_command() -> float:
    return COMMAND


async def _end(conn: Conn, action: str, source_id: UUID, left: Left) -> Ended:
    # Asked for only now: what came before may have waited for the source's row.
    return await request_stop.end_or_go_on(
        conn, request_stop.of_source(action, source_id), left=left()
    )


async def unbind(conn: Conn, source_id: UUID, left: Left = _of_a_command) -> Stopped:
    """Remove the source's binding. Without ``left`` a command asks."""
    async with conn.transaction():
        row = await _locked(conn, source_id)
        existed = await secret_bindings.unbind(conn, row.id)
        requests = await _end(conn, APPROVE, row.id, left)
    if existed:
        audit("source unbound", row)
    return Stopped(existed, requests)


async def disable(conn: Conn, source_id: UUID, left: Left = _of_a_command) -> Stopped:
    """Switch the source off: the emergency stop. Without ``left`` a command asks."""
    async with conn.transaction():
        row = await _locked(conn, source_id)
        was_on = await sources.disable(conn, row.id)
        requests = await _end(conn, ENABLE, row.id, left)
    if was_on:
        audit("source disabled", row)
    return Stopped(was_on, requests)
