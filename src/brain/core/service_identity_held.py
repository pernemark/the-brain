"""What one reading service identity holds, whether it is enabled or not, and the digest of that
(``docs/work/M12-85.md``). For whoever shows or changes it: what a caller may read is
``service_identities.load``, which knows enabled identities only.

The digest is what a change that was made up from a reading sends back. A client is given it, so
nothing that is held may be worked out from it: it is made from the random ``token`` that each row
of the two sets has (migration 0033), never from the principals or the sources. A set that is
written again has new rows, so another digest; an identity that holds nothing has one digest, which
tells no more than that.
"""

from __future__ import annotations

import hashlib
import json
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
        "SELECT s.enabled, "
        "ARRAY(SELECT p.principal FROM service_identity_principals AS p WHERE p.name = s.name), "
        "ARRAY(SELECT r.source_id FROM service_identity_sources AS r WHERE r.name = s.name), "
        "ARRAY(SELECT p.token::text FROM service_identity_principals AS p WHERE p.name = s.name), "
        "ARRAY(SELECT r.token::text FROM service_identity_sources AS r WHERE r.name = s.name) "
        "FROM service_identities AS s WHERE s.name = %s",
        (name,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    digest = _digest(name, row[3], row[4])
    return HeldIdentity(name, row[0], frozenset(row[1]), frozenset(row[2]), digest=digest)


def _digest(name: str, principals: list[str], sources: list[str]) -> str:
    """64 hexadecimal digits of the identity's name and the tokens of its rows, not its flag."""
    rows = [name, sorted(principals), sorted(sources)]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()
