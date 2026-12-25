"""What takes away again: a source's binding (:func:`unbind`) and its switch (:func:`disable`), over
a connection. Each does its work in one transaction, or in a savepoint of the caller's, under the
row lock, and records it as ``brain.operations.onboard`` does.
"""

from __future__ import annotations

from uuid import UUID

from brain.core.catalog import secret_bindings, sources
from brain.operations.onboard import audit
from brain.operations.onboard_source import NOT_FOUND, REMOVED, Conn, Ref, Refused, locked


async def unbind(conn: Conn, ref: Ref) -> bool:
    """Remove the source's binding; True when there was one."""
    async with conn.transaction():
        row = await locked(conn, ref)
        existed = await secret_bindings.unbind(conn, row.id)
    if existed:
        audit("source unbound", row)
    return existed


async def disable(conn: Conn, source_id: UUID) -> bool:
    """Switch the source off; True when it was on. The emergency stop reads no settings, so a row
    that the catalog would refuse, or whose settings cannot be read at all, is switched off too
    (M13-6 decision 17, M13-7 decision 12)."""
    async with conn.transaction():
        row = await sources.lock_state(conn, source_id)
        if row is None:
            raise Refused(NOT_FOUND, "unknown source")
        if row.removed_at is not None:
            raise Refused(REMOVED, "the source was removed", source_id=row.id)
        was_on = await sources.disable(conn, row.id)
    if was_on:
        audit("source disabled", row)
    return was_on
