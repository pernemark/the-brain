"""What one reading service identity holds, whether it is enabled or not, and the version of that
(``docs/work/M12-85.md``). For whoever shows or changes it: what a caller may read is
``service_identities.load``, which knows enabled identities only.

The version is what a change that was made up from a reading sends back, as its ``digest``. The
database makes it, at random, after every change of the identity or of what it holds (migration
0033): a client is given it, so nothing that is held may be worked out from it.
"""

from __future__ import annotations

from typing import Any

import psycopg

from brain.core.service_identities import HeldIdentity, state


async def held(
    conn: psycopg.AsyncConnection[Any], name: str, *, lock: bool = False
) -> HeldIdentity | None:
    """:func:`every` of one identity; None when there is none. ``lock`` as in :func:`state`: what
    is read then is what a writer that was waited for has committed."""
    if await state(conn, name, lock=lock) is None:
        return None
    cursor = await conn.execute(
        "SELECT s.enabled, s.version, "
        "ARRAY(SELECT p.principal FROM service_identity_principals AS p WHERE p.name = s.name), "
        "ARRAY(SELECT r.source_id FROM service_identity_sources AS r WHERE r.name = s.name) "
        "FROM service_identities AS s WHERE s.name = %s",
        (name,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    return HeldIdentity(name, row[0], frozenset(row[2]), frozenset(row[3]), version=row[1])
