"""What one reading service identity holds, whether it is enabled or not, and the digest of that
(``docs/work/M12-85.md``). For whoever shows or changes it: what a caller may read is
``service_identities.load``, which knows enabled identities only.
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
        "ARRAY(SELECT r.source_id FROM service_identity_sources AS r WHERE r.name = s.name) "
        "FROM service_identities AS s WHERE s.name = %s",
        (name,),
    )
    row = await cursor.fetchone()
    return None if row is None else HeldIdentity(name, row[0], frozenset(row[1]), frozenset(row[2]))


def scope_digest(identity: HeldIdentity) -> str:
    """What the identity would read, as 64 hexadecimal digits: its name, principals and sources,
    not its flag. Whoever changes it on the strength of what was shown sends this back."""
    scope = [identity.name, sorted(identity.principals), sorted(map(str, identity.sources))]
    return hashlib.sha256(json.dumps(scope, separators=(",", ":")).encode()).hexdigest()
