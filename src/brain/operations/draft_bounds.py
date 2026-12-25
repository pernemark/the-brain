"""How much a client can leave in the catalog (``docs/work/M13-17.md`` decision 6).

A draft costs whoever looks at the list or at the source: its settings are read, parsed and digested
for the answer. So what is added or changed over the door ``mcp`` has two bounds, both looked at in
the transaction that writes, by the database itself: neither a restart of the console nor two calls
at once pass them. What a person writes in the console has the bound of a request alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from psycopg.types.json import Jsonb

from brain.operations.console_body_policy import TOO_LARGE, TOO_MANY_DRAFTS
from brain.operations.onboard_source import Refused
from brain.operations.read_snapshot import Connection

MAX_SETTINGS_BYTES: Final = 65_536
"""Of the settings as PostgreSQL gives them back: ``1e308`` of a request comes back as 309 digits.
"""
MAX_DRAFTS: Final = 20
"""Sources that no person has confirmed and that are not removed."""

# Not a hash of a name, as the locks of `onboard.add` are: the letters "drafts" as a number.
_LOCK_KEY: Final = int.from_bytes(b"drafts", "big")
_LOCK: Final = "SELECT pg_advisory_xact_lock(%s)"
_DRAFTS: Final = "SELECT count(*) FROM sources WHERE unconfirmed AND removed_at IS NULL"
_BYTES: Final = "SELECT octet_length(%s::jsonb::text)"


async def _number(conn: Connection, query: str, *params: object) -> int:
    row = await (await conn.execute(query.encode(), params)).fetchone()
    if row is None:
        raise LookupError("no row")
    return int(row[0])


async def room_for_one(conn: Connection) -> None:
    """:class:`Refused` unless one more draft may be added. Before the lock of its name is taken:
    its own is held to the end of the transaction, so a second one that is added meanwhile waits
    here and then counts this one."""
    await conn.execute(_LOCK.encode(), (_LOCK_KEY,))
    if await _number(conn, _DRAFTS) >= MAX_DRAFTS:
        raise Refused(TOO_MANY_DRAFTS, TOO_MANY_DRAFTS)


async def small_enough(conn: Connection, config: Mapping[str, Any]) -> None:
    """:class:`Refused` when ``config``, as it is to be stored, is too large. Before it is written:
    of four times the bound, which a request can have, the write and the review are the dear part.
    """
    if await _number(conn, _BYTES, Jsonb(config)) > MAX_SETTINGS_BYTES:
        raise Refused(TOO_LARGE, TOO_LARGE)
